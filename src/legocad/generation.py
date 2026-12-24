"""Orchestrateur de génération : brief -> candidats -> critique -> sélection.

API publique
------------
``GenerationConfig`` valide les options (``candidates`` entre 1 et 4, etc.).
``generate_set(prompt, config)`` retourne un ``GenerationResult`` contenant le
``Brief``, tous les ``Candidate`` (gabarits et/ou LLM), le meilleur candidat
retenu, un statut ``ok``/``degraded``/``failed``, des warnings, une raison de
sélection explicite et l'usage LLM agrégé (tokens).

Règles d'allocation des candidats
---------------------------------
* hybride (``use_llm`` et ``include_templates``) : UN candidat gabarit à
  l'échelle 1 s'il existe + ``candidates`` candidats LLM ; sans gabarit, aucun
  échec factice n'est planifié et le brief avertit que le LLM est seul ;
* hors ligne (``use_llm=False``) : jusqu'à ``candidates`` variantes gabarit
  avec les échelles ``OFFLINE_SCALES`` et les graines ``seed + i`` ; les
  adaptateurs dont les dimensions ne permettent pas ces échelles n'en planifient
  qu'une à l'échelle 1, plutôt que de créer des échecs artificiels ;
* ``include_templates=False`` : ``candidates`` candidats LLM uniquement ;
* ``include_templates=False`` et ``use_llm=False`` : ``ValueError``.

Mapping des catégories (documenté, jamais de repli silencieux sur ``house``)
------------------------------------------------------------------------------
``house``, ``castle``, ``rocket``, ``car``, ``train``, ``tree``, ``spaceship``,
``diorama`` et ``brick`` mappent directement sur le gabarit du même nom.
``train`` a une enveloppe fixe et des options explicites ; ``track`` y est une
peinture de rails sur le châssis, pas une promesse de rails séparés.
``animal`` avec un mot-clé canard/duck/oiseau/bird mappe sur ``duck`` ;
``animal`` générique, ``robot`` et ``unknown`` n'ont PAS de gabarit : échec
explicite hors ligne, ou génération LLM uniquement avec warning en hybride.

Honneteté des mesures
---------------------
* ``critic.evaluate_candidate`` est toujours appelé SANS
  ``candidate_category`` : tous les candidats sont comparés à périmètre
  identique. L'appréciation de catégorie est attachée séparément dans
  ``metadata['category_assessment']`` : gabarit déterministe
  ``{ok: bool, measured: True, source: 'template_metadata'}`` (lu dans les
  métadonnées du gabarit, jamais déduit de la géométrie), LLM
  ``{ok: None, measured: False, source: 'not_inferred'}`` — on ne prétend pas
  déduire la catégorie d'un candidat LLM depuis sa géométrie.
* Les features du brief sans correspondant dans le gabarit produisent un
  warning, jamais un faux check réussi ; les couleurs non mappables ou écrasées
  par une palette sont signalées pareillement.
* La compilation utilise les mêmes ``BrickifyOptions`` que la livraison. Les
  couleurs du brief sont préservées pendant ``clean_colors`` puis les couleurs,
  dimensions et symétries sont mesurées sur ``voxel.from_model(model)``.
* Avec ``gate_max_pieces``, une recherche bornée ne part que de parents valides
  dont la conservation source est mesurée à 1. Elle essaie d'abord des pavages
  sur la même grille, puis régénère certains gabarits à échelle réduite. En
  dernier recours, le rééchantillonnage mesure les rétentions voxel/couleur et
  impose ``source_loss=True`` + ``degraded``. Une variante LLM ne compte aucun
  nouvel appel provider. Sans ce gate, aucune variante budget n'est ajoutée.
* Si une symétrie demandée est cassée par la compilation, au plus
  ``MAX_COMPILE_ATTEMPTS`` passages sont tentés, avec arrêt si un budget est
  dépassé. Les métriques source et finale restent distinctes ; un échec final
  demeure ``degraded``.
* Une ``GenerationError`` LLM ou toute autre exception devient un candidat
  en échec avec ``error``/``metadata`` visibles : jamais de repli maison
  silencieux.
* ``to_dict()`` n'expose ni la grille ni le modèle compilé bruts, ni le
  prompt (sauf ``include_prompt=True``).
"""
from __future__ import annotations

from collections import Counter
import copy
from dataclasses import asdict, dataclass, field, replace
import re
from typing import Any
import unicodedata

from legocad import brickify, critic, designs, text_to_voxel, voxel
from legocad.brief import Brief
from legocad.config import MAX_DIM
from legocad.voxel import VoxelGrid

MAX_CANDIDATES = 4
OFFLINE_SCALES: tuple[float, ...] = (1.0, 0.8, 0.6, 0.45)
_BUDGET_SCALE_TEMPLATES = frozenset({"house", "castle", "rocket"})
_BUDGET_SCALE_LADDER: tuple[float, ...] = (0.90, 0.85, 0.75, 0.70, 0.65)
_BUDGET_RESAMPLE_LADDER: tuple[float, ...] = (0.70, 0.60, 0.50, 0.45, 0.35, 0.25)
_BUDGET_MIN_VOXEL_RETENTION = 0.08
_BUDGET_MIN_COLOR_RETENTION = 0.80
_BUDGET_OPTION_PRESETS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("baseline", {}),
    ("stack", {"bond": "stack"}),
    ("no_tile_cap", {"tile_cap": False}),
    ("stack_no_tile_cap", {"bond": "stack", "tile_cap": False}),
    ("paving_no_tile_cap", {
        "bond": "running", "tile_cap": False, "foundation": True,
        "baseplate": False, "slopes": False, "alternate_axis": False,
    }),
)
MAX_SEED = 0xFFFFFFFF
MAX_TOKENS_LIMIT = 8192  # borne haute validée par text_to_voxel.generate
MAX_COMPILE_ATTEMPTS = 4  # reprise bornée de la symétrie sur le modèle compilé

# Catégories de brief qui mappent directement sur un gabarit du même nom.
_DIRECT_TEMPLATE_CATEGORIES = frozenset(
    {"house", "castle", "rocket", "car", "train", "tree", "spaceship", "diorama", "brick"}
)
# Ces adaptateurs historiques refusent au moins une dimension mise à l'échelle.
# Une seule variante honnête vaut mieux que des échecs dupliqués artificiels.
_SINGLE_SCALE_TEMPLATES = frozenset(
    {"car", "train", "spaceship", "duck", "brick", "diorama"}
)
# Seul proxy documenté pour la catégorie « animal ».
_DUCK_KEYWORDS = ("canard", "canards", "duck", "ducks", "oiseau", "oiseaux",
                  "bird", "birds")

# Rôles de palette déduits des couleurs du brief, par ordre de priorité :
# la 1re couleur du brief peint le 1er rôle listé, etc. Les rôles absents de
# la palette du gabarit et les couleurs excédentaires sont ignorés en warning.
_PALETTE_ROLE_ORDER: dict[str, tuple[str, ...]] = {
    "house": ("wall", "roof", "trim", "door", "base"),
    "castle": ("wall", "trim", "banner", "accent", "base"),
    "rocket": ("body", "nose", "fin", "accent"),
    "car": ("body", "glass"),
    "train": ("body", "trim", "glass", "wheel", "face"),
    "tree": ("foliage", "trunk"),
    "spaceship": ("body", "wing", "canopy", "accent"),
    "diorama": (),
    "brick": ("body",),
    "duck": ("body", "beak"),
}

# Alias documentés : token de feature du brief (snake_case sans accents) ->
# nom de feature paramétrique du gabarit. Un token sans alias et sans
# correspondance directe est « non supporté » -> warning, pas de faux check.
_FEATURE_ALIASES: dict[str, str] = {
    # house
    "porte": "door", "door": "door",
    "fenetre": "windows", "fenetres": "windows",
    "window": "windows", "windows": "windows",
    "toit": "roof", "toiture": "roof", "roof": "roof",
    "cheminee": "chimney", "chimney": "chimney",
    "plancher": "floor", "floor": "floor",
    "chemin": "path", "allee": "path", "path": "path",
    "vegetation": "vegetation", "jardin": "vegetation", "buissons": "vegetation",
    # castle
    "portail": "gate", "grille": "gate", "gate": "gate",
    "meurtriere": "arrow_slits", "meurtrieres": "arrow_slits",
    "arrow_slits": "arrow_slits",
    "merlons": "crenellations", "crenelages": "crenellations",
    "crenellations": "crenellations",
    "donjon": "keep", "keep": "keep",
    "puits": "well", "well": "well",
    "banniere": "banners", "bannieres": "banners", "banners": "banners",
    # rocket
    "nez": "nose", "pointe": "nose", "nose": "nose",
    "aileron": "fins", "ailerons": "fins", "ailettes": "fins", "fins": "fins",
    "hublot": "hublot", "hublots": "hublot",
    "interieur": "internal", "internal": "internal",
    "socle": "base", "base": "base",
    # train
    "roue": "wheels", "roues": "wheels", "wheel": "wheels", "wheels": "wheels",
    "cabine": "cab", "cab": "cab",
    "chaudiere": "boiler", "boiler": "boiler",
    "rail": "track", "rails": "track", "track": "track",
    "railway": "track", "railroad": "track",
    "wagon": "wagon", "wagons": "wagon", "caboose": "wagon",
    "face": "face", "visage": "face",
}

_REPORT_SUMMARY_KEYS = (
    "status", "pieces", "coverage", "gap_count", "removed_cells",
    "source_voxel_count", "source_covered_count", "source_gap_count",
    "islands", "min_stability", "build_error_count", "tipping_joint_count",
    "slopes", "slopes_skipped_symmetry", "symmetry_x_requested",
    "symmetry_clean_skipped", "compile_source_voxels",
    "retry_dropped_voxels", "retained_source_voxels", "coverage_vs_source",
    "source_loss", "tile_cap_count",
)


def _fold(text: str) -> str:
    """Normalise le texte pour la recherche de mots-clés (minuscules, sans accents)."""
    value = text.lower().replace("œ", "oe").replace("æ", "ae")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _has_duck_keyword(prompt: str) -> bool:
    text = _fold(prompt)
    return any(
        re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", text)
        for keyword in _DUCK_KEYWORDS
    )


def _design_category_for(brief: Brief) -> str | None:
    """Catégorie de gabarit documentée pour le brief, ou None si aucune.

    ``animal`` ne mappe sur ``duck`` que si le prompt contient un mot-clé
    canard/duck/oiseau/bird ; ``robot``, ``animal`` générique et ``unknown``
    n'ont aucun gabarit (échec explicite, jamais ``house`` par défaut).
    """
    if brief.category in _DIRECT_TEMPLATE_CATEGORIES:
        return brief.category
    if brief.category == "animal" and _has_duck_keyword(brief.prompt):
        return "duck"
    return None


def _category_match(brief_category: str, design_category: str | None) -> bool:
    """Le gabarit déclaré satisfait-il la catégorie du brief (mapping documenté) ?"""
    if design_category is None:
        return False
    if brief_category == "animal":
        return design_category == "duck"
    return design_category == brief_category


def _template_dimensions(
    brief: Brief,
    category: str,
    scale: float,
    *,
    tile_cap: bool = False,
) -> dict[str, int]:
    """Dimensions source cibles, plafonnées par ``brief.max_*``.

    Quand ``tile_cap`` est actif, une plaque de hauteur est réservée pour la
    finition : la hauteur source visible ne doit pas déjà consommer tout le
    budget. Les adaptateurs à dimensions fixes refusent explicitement un
    ajustement qu'ils ne peuvent pas honorer. À l'échelle 1, ``train`` conserve
    son enveloppe même sous une borne : le module de critique mesure la contrainte sur la
    grille réelle et sur le modèle compilé, sans inventer une échelle impossible.
    """
    defaults = designs.DESIGN_CATEGORIES[category]["defaults"]
    if category == "train" and scale == 1.0:
        return dict(defaults)
    dimensions: dict[str, int] = {}
    for name, field_name in (
        ("width", "max_width"), ("height", "max_height"), ("depth", "max_depth"),
    ):
        target = int(round(defaults[name] * scale))
        cap = getattr(brief, field_name)
        if cap is not None and name == "height" and tile_cap:
            cap = max(1, cap - 1)
        if cap is not None:
            target = min(target, cap)
        dimensions[name] = max(1, target)
    return dimensions


def _palette_from_brief(brief: Brief, category: str) -> tuple[dict[str, str] | None, list[str]]:
    """Palette déduite des couleurs du brief selon les rôles documentés.

    Retourne ``(palette, couleurs_non_mappées)`` ; ``palette=None`` laisse les
    défauts du gabarit. Les couleurs excédentaires ou sans rôle disponible
    sont renvoyées pour être signalées en warning.
    """
    if not brief.colors:
        return None, []
    roles = _PALETTE_ROLE_ORDER.get(category, ())
    available = designs.DESIGN_CATEGORIES[category]["palette"]
    palette: dict[str, str] = {}
    unmapped: list[str] = []
    for index, color in enumerate(brief.colors):
        role = roles[index] if index < len(roles) else None
        if role is not None and role in available:
            palette[role] = color
        else:
            unmapped.append(color)
    return (palette or None), unmapped


def _template_features(brief: Brief, category: str) -> tuple[tuple[str, ...], list[str]]:
    """Features du gabarit : défauts + alias des features requises/interdites.

    Retourne ``(features à passer à make_design, warnings)``. Une feature du
    brief sans correspondant supporté par le gabarit produit un warning ;
    elle n'est jamais déclarée vérifiée. Les features interdites mappées
    retirent le détail correspondant (alias ``no_`` si la sélection finale
    est vide).
    """
    catalog = designs.DESIGN_CATEGORIES[category]
    defaults = tuple(catalog["features"])
    supported = set(catalog.get("supported_features", defaults))
    warnings: list[str] = []
    required: set[str] = set()
    forbidden: set[str] = set()
    for token in brief.required_features:
        name = _FEATURE_ALIASES.get(token, token)
        if name in supported:
            required.add(name)
        else:
            warnings.append(
                f"feature requise {token!r} non supportée par le gabarit {category!r} "
                "(aucun check réussi n'est déclaré)"
            )
    for token in brief.forbidden_features:
        name = _FEATURE_ALIASES.get(token, token)
        if name in supported:
            forbidden.add(name)
        else:
            warnings.append(
                f"feature interdite {token!r} non supportée par le gabarit {category!r} "
                "(aucun check réussi n'est déclaré)"
            )
    selected = (set(defaults) | required) - forbidden
    if not selected and not defaults:
        return (), warnings  # catégorie legacy : pas de features paramétriques
    if selected == set(defaults):
        return (), warnings  # défauts inchangés
    if selected:
        return tuple(sorted(selected)), warnings
    # Sélection vide explicite : retirer tous les défauts via des alias no_.
    return tuple(f"no_{name}" for name in sorted(defaults)), warnings


@dataclass(slots=True)
class GenerationConfig:
    """Options validées d'une génération.

    ``candidates`` est le nombre de candidats LLM si ``use_llm`` (le candidat
    gabarit hybride s'y ajoute s'il existe), sinon le nombre maximal de
    variantes gabarit hors ligne. ``include_templates=False`` et
    ``use_llm=False`` est refusé. ``brickify_options`` pilote la compilation
    évaluée et livrée ; ``preserve_colors`` y est aligné sur le brief.
    ``min_pieces``/``max_pieces`` ajoutent des bornes objectives conjunctives
    avec le prompt ; par défaut, un dépassement laisse le candidat ``degraded``.
    ``gate_max_pieces`` rend cette borne bloquante pendant la sélection et sur
    le LDR final. ``physical_gate`` active la mesure BrickAgent du fichier livré ;
    ces gates durs sont opt-in pour préserver les benchmarks historiques.
    """

    candidates: int = 1
    use_llm: bool = True
    include_templates: bool = True
    max_rounds: int = 2
    temperature: float = 0.4
    seed: int = 0
    max_tokens: int = 1800
    timeout: float = 60.0
    max_width: int | None = None
    min_pieces: int | None = None
    max_pieces: int | None = None
    physical_gate: bool = False
    physical_gate_allow_aliases: bool = False
    gate_max_pieces: bool = False
    brickify_options: brickify.BrickifyOptions = field(
        default_factory=brickify.BrickifyOptions
    )
    name: str = "generation"

    def __post_init__(self) -> None:
        if (
            isinstance(self.candidates, bool)
            or not isinstance(self.candidates, int)
            or not 1 <= self.candidates <= MAX_CANDIDATES
        ):
            raise ValueError(
                f"candidates doit être un entier entre 1 et {MAX_CANDIDATES}"
            )
        for field_name in (
            "use_llm", "include_templates", "physical_gate",
            "physical_gate_allow_aliases", "gate_max_pieces",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise ValueError(f"{field_name} doit être un booléen")
        if not self.use_llm and not self.include_templates:
            raise ValueError(
                "include_templates=False et use_llm=False : aucun candidat ne "
                "serait généré"
            )
        if (
            isinstance(self.max_rounds, bool)
            or not isinstance(self.max_rounds, int)
            or not 1 <= self.max_rounds <= text_to_voxel.MAX_ROUNDS
        ):
            raise ValueError(
                f"max_rounds doit être un entier entre 1 et {text_to_voxel.MAX_ROUNDS}"
            )
        if (
            isinstance(self.temperature, bool)
            or not isinstance(self.temperature, (int, float))
            or not 0.0 <= float(self.temperature) <= 2.0
        ):
            raise ValueError("temperature doit être un nombre entre 0 et 2")
        self.temperature = float(self.temperature)
        if (
            isinstance(self.seed, bool)
            or not isinstance(self.seed, int)
            or not 0 <= self.seed <= MAX_SEED
        ):
            raise ValueError(f"seed doit être un entier entre 0 et {MAX_SEED}")
        if self.seed + self.candidates - 1 > MAX_SEED:
            raise ValueError(
                f"seed + candidates - 1 dépasse {MAX_SEED} (graines seed+i)"
            )
        if (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or not 1 <= self.max_tokens <= MAX_TOKENS_LIMIT
        ):
            raise ValueError(
                f"max_tokens doit être un entier entre 1 et {MAX_TOKENS_LIMIT}"
            )
        if (
            isinstance(self.timeout, bool)
            or not isinstance(self.timeout, (int, float))
            or not float(self.timeout) > 0.0
        ):
            raise ValueError("timeout doit être strictement positif")
        self.timeout = float(self.timeout)
        if self.max_width is not None and (
            isinstance(self.max_width, bool)
            or not isinstance(self.max_width, int)
            or not 1 <= self.max_width <= MAX_DIM
        ):
            raise ValueError(f"max_width doit être un entier entre 1 et {MAX_DIM}")
        for field_name in ("min_pieces", "max_pieces"):
            value = getattr(self, field_name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 1
            ):
                raise ValueError(f"{field_name} doit être un entier strictement positif")
        if (
            self.min_pieces is not None
            and self.max_pieces is not None
            and self.min_pieces > self.max_pieces
        ):
            raise ValueError("min_pieces ne peut pas dépasser max_pieces")
        if not isinstance(self.brickify_options, brickify.BrickifyOptions):
            raise ValueError("brickify_options doit être une instance de BrickifyOptions")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("name doit être une chaîne non vide")


@dataclass(slots=True)
class Candidate:
    """Un candidat de génération.

    ``grid`` (VoxelGrid) et ``model`` (LDrawModel compilé) sont des objets
    bruts conservés pour l'appelant mais exclus de ``to_dict()``. Le nom du
    modèle LLM éventuel est dans ``metadata['model']``. ``error`` non nul
    signifie que le candidat a échoué (génération, compilation ou évaluation).
    """

    id: str
    kind: str  # "template" | "llm"
    grid: VoxelGrid | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    model: Any = None
    report: dict[str, Any] | None = None
    evaluation: dict[str, Any] | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("template", "llm"):
            raise ValueError(f"kind invalide : {self.kind!r} (attendu 'template' ou 'llm')")

    def report_summary(self) -> dict[str, Any] | None:
        """Résumé JSON du rapport de compilation, sans le rapport brut."""
        if self.report is None:
            return None
        return {key: self.report.get(key) for key in _REPORT_SUMMARY_KEYS}

    def to_dict(self) -> dict[str, Any]:
        """Vue JSON : metadata/evaluation/report_summary, sans grid/model bruts."""
        return {
            "id": self.id,
            "kind": self.kind,
            "error": self.error,
            "metadata": self.metadata,
            "evaluation": self.evaluation,
            "report_summary": self.report_summary(),
        }


@dataclass(slots=True)
class GenerationResult:
    """Résultat complet d'un ``generate_set``."""

    brief: Brief
    candidates: list[Candidate]
    best: Candidate | None
    status: str  # "ok" | "degraded" | "failed"
    warnings: list[str]
    selection_reason: str
    usage: dict[str, Any]

    def to_dict(self, include_prompt: bool = False) -> dict[str, Any]:
        """Vue JSON du résultat ; le prompt brut est exclu par défaut."""
        brief_data = self.brief.to_dict()
        if not include_prompt:
            brief_data.pop("prompt", None)
        return {
            "brief": brief_data,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "best_id": self.best.id if self.best is not None else None,
            "status": self.status,
            "warnings": list(self.warnings),
            "selection_reason": self.selection_reason,
            "usage": dict(self.usage),
        }


def _mirror_union_x(grid: VoxelGrid, preferred_colors: tuple[str, ...]) -> tuple[VoxelGrid, bool]:
    """Rend la grille exactement symétrique en X, sans agrandir ses bornes.

    L'union avec le miroir préserve la silhouette. Sur une paire de couleurs
    contradictoires, la couleur demandée dans le brief puis la fréquence globale
    et enfin le code LDraw départagent de façon déterministe et symétrique.
    La constructibilité est revérifiée ensuite par ``brickify`` et ``critic`` ;
    cette transformation ne prouve jamais les features sémantiques.
    """
    mirrored = grid.mirror_x()
    if grid.cells == mirrored.cells:
        return grid, False
    if not grid.cells:
        return grid, False
    min_x = min(x for x, _y, _z in grid.cells)
    max_x = max(x for x, _y, _z in grid.cells)
    mirror_at = min_x + max_x
    counts = Counter(grid.cells.values())
    preferred = frozenset(preferred_colors)

    def preference(color: str) -> tuple[bool, int, str]:
        return color in preferred, counts[color], color

    cells: dict[tuple[int, int, int], str] = {}
    for (x, y, z), color in grid.cells.items():
        opposite = (mirror_at - x, y, z)
        other = grid.cells.get(opposite)
        chosen = color if other is None else max((color, other), key=preference)
        cells[(x, y, z)] = chosen
        cells[opposite] = chosen
    return VoxelGrid(cells), True


def _strip_tile_cap(
    grid: VoxelGrid,
    source: VoxelGrid,
    options: brickify.BrickifyOptions,
    cap_cells: set[tuple[int, int, int]] | None = None,
) -> VoxelGrid:
    """Retire le cap réel de la passe pour éviter de l'empiler à la reprise.

    ``cap_cells`` vient du modèle compilé dans le repère commun des passes.
    Le recalcul depuis ``source`` est seulement un fallback pour les mocks et
    anciens modèles.
    """
    if not options.tile_cap or not grid.cells:
        return grid
    if cap_cells is not None:
        cap = set(cap_cells)
    else:
        normalized_source = source.normalize()
        offset = (
            (
                min(x for x, _y, _z in source.cells),
                min(y for _x, y, _z in source.cells),
                min(z for _x, _y, z in source.cells),
            )
            if source.cells else (0, 0, 0)
        )
        cap = {
            (x + offset[0], y + offset[1], z + offset[2])
            for x, y, z in brickify.tile_cap_cells(normalized_source)
        }
    return VoxelGrid({
        coordinate: color
        for coordinate, color in grid.cells.items()
        if coordinate not in cap
    })


def _model_cap_cells(
    model: Any, offset: tuple[int, int, int] = (0, 0, 0)
) -> set[tuple[int, int, int]] | None:
    """Cap réel ramené dans le repère commun des passes de compilation."""
    raw = getattr(model, "tile_cap_cells", None)
    if raw is None:
        return None
    return {
        (int(x) + offset[0], int(y) + offset[1], int(z) + offset[2])
        for x, y, z in raw
    }


def _compile_and_evaluate(
    candidate: Candidate,
    brief: Brief,
    grid: VoxelGrid,
    name: str,
    options: brickify.BrickifyOptions,
) -> Candidate:
    """Compile avec les options de livraison puis évalue le modèle réel.

    La grille source est conservée pour rejouer la compilation. Les couleurs,
    dimensions et la symétrie sont mesurées sur ``voxel.from_model(model)``.
    Surtout, une reprise ne peut pas faire disparaître silencieusement des
    voxels source : les pertes sont comptées et le gate de couverture les
    refuse, même si une passe suivante affiche une couverture de 1.
    """
    if brief.max_height is not None and brief.max_height < 2 and options.tile_cap:
        # Une plaque source + un cap ne peuvent pas tenir dans une hauteur 1.
        options = replace(options, tile_cap=False)
        candidate.metadata.setdefault("warnings", []).append(
            "cap de finition désactivé : max_height=1 ne laisse pas la place "
            "pour une plaque source et un cap"
        )
    candidate.metadata["brickify_options"] = asdict(options)
    candidate.metadata["source_symmetry_mismatch"] = critic.symmetry_mismatch(grid)
    if brief.symmetry is True:
        grid, applied = _mirror_union_x(grid, brief.colors)
        candidate.metadata["symmetry_transform"] = {
            "method": "mirror-union-x-v1",
            "applied": applied,
        }
        if applied:
            candidate.metadata.setdefault("warnings", []).append(
                "symétrie X imposée par union miroir ; les détails sémantiques "
                "ne sont pas revérifiés par cette transformation"
            )
    grid = VoxelGrid(dict(sorted(grid.normalize().cells.items())))
    candidate.grid = grid
    first_pass_cells = set(grid.cells)
    candidate.metadata["compile_source_voxels"] = len(first_pass_cells)
    # Seules les cellules de la première source alimentent le gate. Les
    # cellules ajoutées par une transformation restent visibles dans les événements.
    retry_dropped_cells: set[tuple[int, int, int]] = set()
    retry_drop_events: list[dict[str, Any]] = []
    evaluated_grid: VoxelGrid | None = None

    # Chaque passe conserve sa source dans candidate.grid. Une reprise part du
    # modèle réel précédent, mais les cellules perdues sont enregistrées avant
    # d'accepter la grille suivante.
    for attempt in range(1, MAX_COMPILE_ATTEMPTS + 1):
        candidate.metadata["compilation_attempts"] = attempt
        grid = VoxelGrid(dict(sorted(grid.cells.items())))
        candidate.grid = grid
        pass_cells = set(grid.cells)
        pass_offset = (
            (
                min(x for x, _y, _z in grid.cells),
                min(y for _x, y, _z in grid.cells),
                min(z for _x, _y, z in grid.cells),
            )
            if grid.cells else (0, 0, 0)
        )
        try:
            model, report = brickify.brickify(grid, name, options)
        except Exception as exc:  # échec visible, jamais de repli silencieux
            candidate.error = f"compilation brickify échouée : {type(exc).__name__}: {exc}"
            return candidate
        try:
            raw_evaluated = voxel.from_model(model, normalize=False)
            evaluated_grid = raw_evaluated.translate(*pass_offset)
            final_mismatch = critic.symmetry_mismatch(evaluated_grid)
            over_budget = (
                brief.max_pieces is not None
                and int(report.get("pieces_total", report.get("pieces", 0)))
                > brief.max_pieces
            ) or any(
                maximum is not None and actual > maximum
                for maximum, actual in zip(
                    (brief.max_width, brief.max_height, brief.max_depth),
                    evaluated_grid.size(),
                )
            )
            coverage_check = critic.compile_coverage_check(report)
            symmetry_repair = (
                brief.symmetry is True and final_mismatch not in (0.0, None)
            )
            coverage_repair = brief.symmetry is True and not coverage_check["ok"]
            if (
                (symmetry_repair or coverage_repair)
                and attempt < MAX_COMPILE_ATTEMPTS
                and not over_budget
            ):
                retry_grid = _strip_tile_cap(
                    evaluated_grid, grid, options,
                    cap_cells=_model_cap_cells(model, pass_offset),
                )
                new_grid, applied = _mirror_union_x(retry_grid, brief.colors)
                new_grid = VoxelGrid(dict(sorted(new_grid.cells.items())))
                dropped = pass_cells - set(new_grid.cells)
                source_dropped = dropped & first_pass_cells
                retry_dropped_cells.update(source_dropped)
                retry_drop_events.append({
                    "attempt": attempt,
                    "dropped_voxels": len(dropped),
                    "source_dropped_voxels": len(source_dropped),
                    "dropped_cells": sorted(dropped)[:20],
                    "changed": new_grid.cells != grid.cells,
                })
                reasons: list[str] = []
                if symmetry_repair:
                    reasons.append(f"symétrie X mismatch={final_mismatch:.6f}")
                if coverage_repair:
                    reasons.append(
                        f"couverture={report.get('coverage')!r}, "
                        f"gaps={report.get('gap_count')!r}"
                    )
                candidate.metadata.setdefault("warnings", []).append(
                    "reprise de compilation ("
                    + " ; ".join(reasons)
                    + ") : cap réel retiré, union miroir puis compilation suivante"
                )
                if source_dropped:
                    candidate.metadata.setdefault("warnings", []).append(
                        f"reprise : {len(source_dropped)} voxel(s) de la première "
                        "source sont absents de la grille suivante ; "
                        "compile_coverage restera faux pour ce candidat"
                    )
                if new_grid.cells == grid.cells:
                    # Pas de travail inutile sur une grille identique (notamment
                    # une grille vide) : conserver le rapport imparfait visible.
                    candidate.metadata.setdefault("warnings", []).append(
                        "reprise sans changement de grille : arrêt anticipé"
                    )
                    candidate.model = model
                    candidate.report = report
                    break
                candidate.grid = new_grid
                transform = candidate.metadata.setdefault(
                    "symmetry_transform",
                    {"method": "mirror-union-x-v1", "applied": False},
                )
                transform["applied"] = bool(transform.get("applied") or applied)
                transform["compile_repairs"] = int(
                    transform.get("compile_repairs", 0)
                ) + 1
                grid = new_grid
                continue
        except Exception as exc:
            candidate.error = f"évaluation critic échouée : {type(exc).__name__}: {exc}"
            return candidate
        candidate.model = model
        candidate.report = report
        break

    assert evaluated_grid is not None  # invariant : au moins une passe aboutit ou retourne
    if candidate.model is None or candidate.report is None:
        candidate.error = "compilation terminée sans modèle/rapport conservable"
        return candidate
    final_cells = set(evaluated_grid.cells)
    retained_source = len(first_pass_cells & final_cells)
    coverage_vs_source = (
        round(retained_source / len(first_pass_cells), 6)
        if first_pass_cells else None
    )
    retry_dropped_voxels = len(retry_dropped_cells)
    candidate.metadata.update({
        "retry_dropped_voxels": retry_dropped_voxels,
        "retry_drop_events": retry_drop_events,
        "retained_source_voxels": retained_source,
        "coverage_vs_source": coverage_vs_source,
    })
    candidate.report.update({
        "compile_source_voxels": len(first_pass_cells),
        "retry_dropped_voxels": retry_dropped_voxels,
        "retry_drop_events": retry_drop_events,
        "retained_source_voxels": retained_source,
        "coverage_vs_source": coverage_vs_source,
    })
    removed_cells = int(candidate.report.get("removed_cells", 0) or 0)
    source_loss = removed_cells > 0 or (
        coverage_vs_source is not None and coverage_vs_source < 1.0
    )
    candidate.metadata["source_loss"] = source_loss
    candidate.report["source_loss"] = source_loss
    if source_loss:
        candidate.metadata.setdefault("warnings", []).append(
            "perte de volume source documentée (référence = grille de compilation "
            "après mirror-union éventuelle) : "
            f"removed_cells={removed_cells}, coverage_vs_source={coverage_vs_source} ; "
            "le résultat sera marqué degraded même si les checks objectifs passent"
        )
    try:
        candidate.metadata["evaluation_grid"] = {
            "source": "compiled_model.bricks",
            "voxels": evaluated_grid.count(),
            "size": evaluated_grid.size(),
        }
        candidate.evaluation = critic.evaluate_candidate(
            brief, evaluated_grid, candidate.model, candidate.report
        )
        if "symmetry_transform" in candidate.metadata:
            candidate.metadata["symmetry_transform"]["final_mismatch"] = (
                candidate.evaluation.get("design", {}).get("symmetry_mismatch")
            )
    except Exception as exc:
        candidate.error = f"évaluation critic échouée : {type(exc).__name__}: {exc}"
        return candidate
    return candidate


def _template_candidate(
    brief: Brief,
    config: GenerationConfig,
    index: int,
    scale: float,
    design_category: str | None,
) -> Candidate:
    """Construit un candidat gabarit (échec explicite si aucun gabarit ne mappe)."""
    candidate_id = f"template-{index}"
    seed = config.seed + index
    metadata: dict[str, Any] = {
        "scale": scale,
        "seed": seed,
        "design_category": design_category,
        "warnings": [],
        # Appréciation de catégorie lue dans le catalogue/métadonnées du
        # gabarit (déterministe), jamais déduite de la géométrie.
        "category_assessment": {
            "ok": _category_match(brief.category, design_category),
            "measured": True,
            "source": "template_metadata",
        },
    }
    candidate = Candidate(id=candidate_id, kind="template", metadata=metadata)
    if design_category is None:
        available = ", ".join(sorted(designs.DESIGN_CATEGORIES))
        if brief.category == "animal":
            detail = (
                "la catégorie 'animal' n'a de gabarit que pour les mots-clés "
                "canard/duck/oiseau/bird (gabarit 'duck')"
            )
        else:
            detail = f"aucun gabarit ne correspond à la catégorie {brief.category!r}"
        candidate.error = (
            f"pas de gabarit template : {detail} ; gabarits disponibles : "
            f"{available}. Aucun repli silencieux sur 'house'."
        )
        return candidate
    try:
        dimensions = _template_dimensions(
            brief,
            design_category,
            scale,
            tile_cap=config.brickify_options.tile_cap,
        )
        palette, unmapped = _palette_from_brief(brief, design_category)
        features, feature_warnings = _template_features(brief, design_category)
        if design_category == "train" and brief.colors:
            metadata["warnings"].append(
                "palette train attribuée par ordre de rôles, pas par objet nommé : "
                "un check color_present ne prouve pas la couleur du wagon, des "
                "rails ou du visage"
            )
        for color in unmapped:
            metadata["warnings"].append(
                f"couleur LDraw {color} non mappée sur un rôle de palette du "
                f"gabarit {design_category!r}"
            )
        metadata["warnings"].extend(feature_warnings)
        grid, design_meta = designs.make_design(
            design_category,
            width=dimensions["width"],
            height=dimensions["height"],
            depth=dimensions["depth"],
            palette=palette,
            features=features,
            seed=seed,
        )
    except Exception as exc:
        candidate.error = (
            f"gabarit {design_category!r} refusé : {type(exc).__name__}: {exc}"
        )
        return candidate
    metadata.update(design_meta)
    actual_palette = design_meta.get("palette", {})
    for role, requested_color in (palette or {}).items():
        actual_color = actual_palette.get(role)
        if actual_color != requested_color:
            metadata["warnings"].append(
                f"couleur LDraw {requested_color} du rôle {role!r} non conservée "
                f"par le gabarit {design_category!r} (palette réelle : "
                f"{actual_color!r}) ; la contrainte sera mesurée sur le modèle compilé"
            )
    # L'appréciation est recalculée depuis les métadonnées réellement
    # retournées par le gabarit (source 'template_metadata').
    metadata["category_assessment"] = {
        "ok": _category_match(brief.category, design_meta.get("category")),
        "measured": True,
        "source": "template_metadata",
    }
    return _compile_and_evaluate(
        candidate, brief, grid, f"{config.name}-{candidate_id}", config.brickify_options
    )


def _llm_candidate(brief: Brief, config: GenerationConfig, index: int) -> Candidate:
    """Construit un candidat LLM ; toute exception devient un échec visible."""
    candidate_id = f"llm-{index}"
    # Variation de température +0.1 par index, plafonnée à 2 (bruit flottant
    # arrondi à 6 décimales pour des métadonnées propres).
    temperature = round(min(2.0, config.temperature + 0.1 * index), 6)
    seed = config.seed + index
    metadata: dict[str, Any] = {
        "temperature": temperature,
        "seed": seed,
        "warnings": [],
        # On ne déduit jamais la catégorie d'un candidat LLM de sa géométrie.
        "category_assessment": {"ok": None, "measured": False, "source": "not_inferred"},
    }
    candidate = Candidate(id=candidate_id, kind="llm", metadata=metadata)
    response_meta: dict[str, Any] = {}

    def merge_response_meta() -> None:
        for key, value in response_meta.items():
            if value is not None:
                metadata[key] = value

    try:
        grid, meta = text_to_voxel.generate(
            brief.prompt,
            use_llm=True,
            name=f"{config.name}-{candidate_id}",
            verbose=False,
            guidance=brief.guidance(),
            allow_heuristic_fallback=False,
            temperature=temperature,
            seed=seed,
            max_tokens=config.max_tokens,
            timeout=config.timeout,
            max_rounds=config.max_rounds,
            response_meta=response_meta,
        )
    except text_to_voxel.GenerationError as exc:
        merge_response_meta()
        for key, value in (exc.meta or {}).items():
            if value is not None:
                metadata[key] = value
        candidate.error = f"génération LLM échouée : {exc}"
        return candidate
    except Exception as exc:
        merge_response_meta()
        candidate.error = f"génération LLM échouée : {type(exc).__name__}: {exc}"
        return candidate
    merge_response_meta()
    for key, value in meta.items():
        if value is not None:
            metadata[key] = value
    if meta.get("warning"):
        metadata["warnings"].append(str(meta["warning"]))
    if meta.get("mode") != "llm":
        # Defensive : allow_heuristic_fallback=False doit l'empêcher ; si un
        # repli heuristique apparaissait malgré tout, il serait visible.
        metadata["warnings"].append(
            f"mode de génération inattendu {meta.get('mode')!r} alors que le "
            "repli heuristique est interdit"
        )
    metadata["category_assessment"] = {
        "ok": None,
        "measured": False,
        "source": "not_inferred",
    }
    return _compile_and_evaluate(
        candidate, brief, grid, f"{config.name}-{candidate_id}", config.brickify_options
    )


def _candidate_pieces_total(candidate: Candidate) -> int | None:
    report = candidate.report or {}
    value = report.get("pieces_total", report.get("pieces"))
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _valid_within_budget(candidate: Candidate, max_pieces: int) -> bool:
    pieces = _candidate_pieces_total(candidate)
    return (
        (candidate.evaluation or {}).get("valid") is True
        and pieces is not None
        and pieces <= max_pieces
    )


def _numeric_one(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value == 1.0
    )


def _zero_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value == 0


def _lossless_compilation(candidate: Candidate) -> bool:
    """Mesures explicites qu'une compilation n'a perdu aucune cellule source."""
    report = candidate.report or {}
    return (
        candidate.metadata.get("source_loss") is False
        and _numeric_one(report.get("coverage"))
        and _numeric_one(report.get("coverage_vs_source"))
        and _zero_count(report.get("gap_count"))
        and _zero_count(report.get("removed_cells"))
        and _zero_count(report.get("retry_dropped_voxels"))
    )


def _strict_budget_candidate(candidate: Candidate, max_pieces: int) -> bool:
    """Variante sans perte acceptée par les phases options/échelle/resample.

    Toutes les mesures sont exigées : une valeur absente, ``None`` ou un
    booléen n'est jamais converti en zéro ou en un. Le resampling est accepté ici
    seulement si sa propre compilation conserve sa grille réduite ; la perte
    par rapport à la grille parente est ajoutée ensuite et impose ``degraded``.
    """
    pieces = _candidate_pieces_total(candidate)
    return (
        (candidate.evaluation or {}).get("eligible") is True
        and pieces is not None
        and pieces <= max_pieces
        and _lossless_compilation(candidate)
    )


def _compile_budget_variant(
    parent: Candidate,
    brief: Brief,
    config: GenerationConfig,
    preset: str,
    changes: dict[str, Any],
    *,
    grid: VoxelGrid | None = None,
    tier: int = 0,
    method: str = "options",
    details: dict[str, Any] | None = None,
) -> Candidate:
    raw_options = parent.metadata.get("brickify_options", {})
    base_options = (
        brickify.BrickifyOptions(**raw_options)
        if isinstance(raw_options, dict) and raw_options
        else config.brickify_options
    )
    options = replace(base_options, **changes)
    metadata = copy.deepcopy(parent.metadata)
    budget = {
        "method": method,
        "preset": preset,
        "parent_id": parent.id,
        "parent_pieces_total": _candidate_pieces_total(parent),
        **(details or {}),
    }
    metadata["budget_parent_id"] = parent.id
    metadata["budget_tier"] = tier
    metadata["budget"] = budget
    suffix = f"-{details['factor']}" if details and "factor" in details else ""
    source_grid = parent.grid if grid is None else grid
    assert source_grid is not None  # les parents sont filtrés avec une grille
    candidate = Candidate(
        id=f"budget-{parent.id}-{method}-{preset}{suffix}",
        kind=parent.kind,
        grid=source_grid,
        metadata=metadata,
    )
    return _compile_and_evaluate(
        candidate, brief, source_grid, f"{config.name}-{candidate.id}", options
    )


def _area_majority_resample(grid: VoxelGrid, factor: float) -> tuple[VoxelGrid, dict[str, Any]]:
    """Réduit une grille par zones, avec couleur majoritaire déterministe."""
    source = grid.normalize()
    old_size = source.size()
    new_size = tuple(max(1, round(value * factor)) for value in old_size)
    groups: dict[tuple[int, int, int], Counter[str]] = {}
    for (x, y, z), color in source.cells.items():
        target = (
            min(new_size[0] - 1, x * new_size[0] // old_size[0]),
            min(new_size[1] - 1, y * new_size[1] // old_size[1]),
            min(new_size[2] - 1, z * new_size[2] // old_size[2]),
        )
        groups.setdefault(target, Counter())[color] += 1
    cells: dict[tuple[int, int, int], str] = {}
    retained_colors = 0
    for target, counts in groups.items():
        color = min(counts, key=lambda code: (-counts[code], code))
        cells[target] = color
        retained_colors += counts[color]
    total = source.count()
    metrics: dict[str, Any] = {
        "factor": factor,
        "original_size": old_size,
        "resampled_size": new_size,
        "original_voxels": total,
        "resampled_voxels": len(cells),
        "voxel_retention": round(len(cells) / total, 6) if total else 0.0,
        "color_retention": round(retained_colors / total, 6) if total else 0.0,
    }
    return VoxelGrid(cells), metrics


def _budget_attempt_summary(attempts: list[Candidate]) -> str:
    """Résume les mesures et conserve les erreurs des essais non retenus."""
    measured = [c for c in attempts if _candidate_pieces_total(c) is not None]
    if measured:
        best = min(measured, key=lambda c: (_candidate_pieces_total(c) or 0, c.id))
        report = best.report or {}
        summary = (
            f"meilleur essai {best.id}: pieces={_candidate_pieces_total(best)}, "
            f"coverage={report.get('coverage')}, gaps={report.get('gap_count')}, "
            f"removed={report.get('removed_cells')}, "
            f"eligible={(best.evaluation or {}).get('eligible')}"
        )
    else:
        summary = "aucune variante mesurée"
    errors = [candidate for candidate in attempts if candidate.error]
    if errors:
        details = " | ".join(
            f"{candidate.id[:100]}: {(candidate.error or '')[:300]}"
            for candidate in errors[:3]
        )
        summary += f" ; {len(errors)} erreur(s) d'essai: {details}"
    return summary[:2_000]


def _budget_search_candidates(
    brief: Brief,
    config: GenerationConfig,
    candidates: list[Candidate],
    warnings: list[str],
) -> list[Candidate]:
    """Recherche bornée de variantes sous budget, du moins au plus destructeur."""
    max_pieces = brief.max_pieces
    if max_pieces is None or any(
        _valid_within_budget(candidate, max_pieces) for candidate in candidates
    ):
        return []
    parents = [
        candidate for candidate in candidates
        if (candidate.evaluation or {}).get("valid") is True
        and candidate.grid is not None
        and (_candidate_pieces_total(candidate) or 0) > max_pieces
        # Ne jamais recompiler une grille déjà réduite comme si elle était la
        # source initiale : cela effacerait la perte du parent dans les métriques.
        and _lossless_compilation(candidate)
    ]
    if not parents:
        return []

    # Phase 0 : même grille et mêmes couleurs, uniquement le pavage change.
    attempts: list[Candidate] = []
    accepted: list[Candidate] = []
    for parent in parents:
        for preset, changes in _BUDGET_OPTION_PRESETS[1:]:
            candidate = _compile_budget_variant(parent, brief, config, preset, changes)
            attempts.append(candidate)
            if _strict_budget_candidate(candidate, max_pieces):
                accepted.append(candidate)
    if accepted:
        warnings.append(
            f"recherche budget options: {len(attempts)} variantes, "
            f"{len(accepted)} retenues sur la même grille, sans perte de compilation"
        )
        return accepted
    warnings.append(
        f"recherche budget options: {len(attempts)} variantes sans solution; "
        + _budget_attempt_summary(attempts)
    )

    # Phase 1 : échelles intermédiaires des seuls gabarits qui les supportent.
    categories = sorted({
        str(candidate.metadata.get("design_category"))
        for candidate in parents
        if candidate.metadata.get("design_category") in _BUDGET_SCALE_TEMPLATES
    })
    if categories:
        attempts = []
        seed_index = min(2, MAX_SEED - config.seed)
        for scale in _BUDGET_SCALE_LADDER:
            scale_accepted: list[Candidate] = []
            for category in categories:
                parent = next(
                    c for c in parents if c.metadata.get("design_category") == category
                )
                for preset, changes in _BUDGET_OPTION_PRESETS:
                    variant_config = replace(
                        config,
                        brickify_options=replace(config.brickify_options, **changes),
                    )
                    candidate = _template_candidate(
                        brief, variant_config, seed_index, scale, category
                    )
                    candidate.id = f"budget-scale-{scale}-{category}-{preset}"
                    candidate.metadata["budget_parent_id"] = parent.id
                    candidate.metadata["budget_tier"] = 0
                    candidate.metadata["budget"] = {
                        "method": "template_scale",
                        "preset": preset,
                        "parent_id": parent.id,
                        "parent_pieces_total": _candidate_pieces_total(parent),
                        "scale": scale,
                    }
                    attempts.append(candidate)
                    if _strict_budget_candidate(candidate, max_pieces):
                        scale_accepted.append(candidate)
            if scale_accepted:
                warnings.append(
                    f"recherche budget échelle={scale}: {len(scale_accepted)} "
                    "variantes régénérées à échelle réduite, sans perte de compilation"
                )
                return scale_accepted
        warnings.append(
            f"recherche budget échelles: {len(attempts)} variantes sans solution; "
            + _budget_attempt_summary(attempts)
        )

    # Phase 2 : dernier recours pour une grille legacy à dimensions fixes.
    # La perte est mesurée et impose le statut degraded, jamais un succès silencieux.
    parent = min(parents, key=lambda c: (-_selection_score(c), c.id))
    assert parent.grid is not None  # filtré dans parents
    attempts = []
    for factor in _BUDGET_RESAMPLE_LADDER:
        grid, metrics = _area_majority_resample(parent.grid, factor)
        if (
            metrics["voxel_retention"] < _BUDGET_MIN_VOXEL_RETENTION
            or metrics["color_retention"] < _BUDGET_MIN_COLOR_RETENTION
        ):
            continue
        factor_accepted: list[Candidate] = []
        for preset, changes in _BUDGET_OPTION_PRESETS:
            candidate = _compile_budget_variant(
                parent, brief, config, preset, changes,
                grid=grid,
                tier=1,
                method="area_majority_resample",
                details=metrics,
            )
            attempts.append(candidate)
            if not _strict_budget_candidate(candidate, max_pieces):
                continue
            candidate.metadata["source_loss"] = True
            assert candidate.report is not None  # garanti par _strict_budget_candidate
            candidate.report["source_loss"] = True
            candidate.metadata.setdefault("warnings", []).append(
                "budget: rééchantillonnage "
                f"factor={factor}, voxels={metrics['resampled_voxels']}/"
                f"{metrics['original_voxels']} ({metrics['voxel_retention']:.1%}), "
                f"couleur_pondérée={metrics['color_retention']:.1%} ; "
                "détails sémantiques non garantis"
            )
            factor_accepted.append(candidate)
        if factor_accepted:
            warnings.append(
                f"recherche budget rééchantillonnage factor={factor}: "
                f"{len(factor_accepted)} variante(s) retenues avec degradation mesurée"
            )
            return factor_accepted
    warnings.append(
        "recherche budget rééchantillonnage: aucune variante acceptable; "
        + _budget_attempt_summary(attempts)
    )
    return []


def _selection_score(candidate: Candidate) -> float:
    value = (candidate.evaluation or {}).get("selection_score")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _source_loss_reason(candidate: Candidate) -> str:
    """Décrit une perte de volume sans la convertir en faux succès."""
    if not candidate.metadata.get("source_loss"):
        return ""
    budget = candidate.metadata.get("budget")
    if isinstance(budget, dict) and budget.get("method") == "area_majority_resample":
        return (
            "rééchantillonnage budget avec perte de détail mesurée : "
            f"factor={budget.get('factor')}, "
            f"voxel_retention={budget.get('voxel_retention')}, "
            f"color_retention={budget.get('color_retention')} ; "
            "détails sémantiques non garantis"
        )
    report = candidate.report or {}
    return (
        "perte de volume source documentée (référence post mirror-union "
        f"éventuelle, removed_cells={report.get('removed_cells', 0)}, "
        f"coverage_vs_source={report.get('coverage_vs_source')})"
    )


def _select(
    candidates: list[Candidate],
    warnings: list[str],
    *,
    optional_failure_ok: bool = False,
    hard_max_pieces: bool = False,
    max_pieces: int | None = None,
) -> tuple[Candidate | None, str, str]:
    """Sélectionne le meilleur candidat ; ne retourne jamais un invalide comme succès.

    En mode hors ligne, les variantes sont des alternatives : l'échec d'une
    échelle facultative ne dégrade pas un autre candidat éligible. Les échecs
    restent néanmoins dans les warnings et la raison de sélection.
    """
    failed = [c for c in candidates if c.error is not None]
    evaluated = [c for c in candidates if c.evaluation is not None]

    def hard_budget_ok(candidate: Candidate) -> bool:
        if not hard_max_pieces or max_pieces is None:
            return True
        report = candidate.report or {}
        value = report.get("pieces_total", report.get("pieces"))
        return (
            isinstance(value, int)
            and not isinstance(value, bool)
            and 0 <= value <= max_pieces
        )

    hard_failed = [
        c for c in evaluated
        if (c.evaluation or {}).get("valid") and not hard_budget_ok(c)
    ]
    eligible = [
        c for c in evaluated
        if (c.evaluation or {}).get("eligible") and hard_budget_ok(c)
    ]
    valid = [
        c for c in evaluated
        if (c.evaluation or {}).get("valid") and hard_budget_ok(c)
    ]
    # Meilleur score ; à score égal, l'identifiant le plus petit (déterministe).
    def best_of(pool: list[Candidate]) -> Candidate:
        return min(pool, key=lambda c: (-_selection_score(c), c.id))

    if eligible:
        best = best_of(eligible)
        loss_reason = _source_loss_reason(best)
        status = (
            "degraded"
            if loss_reason or (failed and not optional_failure_ok)
            else "ok"
        )
        reason = (
            f"candidat {best.id!r} éligible retenu : meilleur selection_score "
            f"({_selection_score(best):.6f}) parmi {len(eligible)} candidat(s) "
            f"éligible(s) sur {len(candidates)} prévu(s)"
        )
        if failed:
            reason += f" ; {len(failed)} candidat(s) prévu(s) en échec"
        if loss_reason:
            reason += f" ; {loss_reason} ; statut degraded"
            warnings.append(f"candidat retenu {best.id} : {loss_reason}")
        return best, status, reason
    if valid:
        best = best_of(valid)
        unsatisfied = sorted(
            {
                str(check.get("code"))
                for check in (best.evaluation or {}).get("objective_checks", [])
                if check.get("ok") is False
            }
        )
        constraints = ", ".join(unsatisfied) if unsatisfied else "non précisées"
        warnings.append(
            "aucun candidat éligible : les contraintes objectives non "
            f"satisfaites restent visibles (checks ok=false : {constraints})"
        )
        reason = (
            f"aucun candidat éligible : candidat valide {best.id!r} retenu "
            f"(meilleur selection_score {_selection_score(best):.6f}) avec des "
            f"contraintes non satisfaites ({constraints}) ; statut degraded"
        )
        loss_reason = _source_loss_reason(best)
        if loss_reason:
            reason += f" ; {loss_reason}"
            warnings.append(f"candidat retenu {best.id} : {loss_reason}")
        return best, "degraded", reason
    if hard_failed and hard_max_pieces and max_pieces is not None:
        reason = (
            "aucun candidat valide ne respecte le gate dur "
            f"max_pieces={max_pieces} (pieces_total, extras SNOT compris) ; "
            f"{len(hard_failed)} candidat(s) mesuré(s) au-delà ou sans mesure"
        )
        warnings.append(reason)
    elif failed and not evaluated:
        reason = (
            f"aucun candidat valide : les {len(failed)} candidat(s) prévu(s) "
            "ont tous échoué (voir error par candidat)"
        )
    else:
        reason = (
            "aucun candidat valide : aucun candidat ne satisfait la porte de "
            "constructibilité (validity)"
        )
    return None, "failed", reason


def _aggregate_usage(candidates: list[Candidate]) -> dict[str, Any]:
    """Agrège appels provider tentés et tokens rapportés, y compris en échec."""
    usage: dict[str, Any] = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "llm_calls": 0,
        "models": [],
    }
    models: set[str] = set()
    for candidate in candidates:
        if candidate.kind != "llm":
            continue
        # Une variante budget réutilise la grille et les métadonnées de son
        # parent ; elle ne déclenche aucun nouvel appel provider.
        if candidate.metadata.get("budget_parent_id") is not None:
            continue
        model_name = candidate.metadata.get("model")
        if isinstance(model_name, str) and model_name:
            models.add(model_name)
        # llm_calls compte les appels provider, pas les candidats : un candidat
        # multi-rounds peut en contenir plusieurs. Les anciens mocks sans ce
        # champ conservent le fallback historique d'un appel par candidat.
        raw_calls = candidate.metadata.get("llm_calls")
        if (
            isinstance(raw_calls, bool)
            or not isinstance(raw_calls, int)
            or raw_calls < 0
        ):
            calls = 1
        else:
            calls = raw_calls
        usage["llm_calls"] += calls
        raw = candidate.metadata.get("usage")
        if not isinstance(raw, dict):
            continue
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = raw.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            usage[key] += int(value)
    usage["models"] = sorted(models)
    return usage


def generate_set(prompt: str, config: GenerationConfig | None = None) -> GenerationResult:
    """Génère un set de candidats pour ``prompt`` et sélectionne le meilleur.

    Le brief est extrait par ``Brief.from_prompt``. Les erreurs de generation
    LLM, de gabarit, de compilation ou d'évaluation deviennent des candidats
    en échec visibles ; seule une entrée invalide (prompt vide, config
    invalide) lève une exception.
    """
    if config is None:
        config = GenerationConfig()
    if not isinstance(config, GenerationConfig):
        raise TypeError("config doit être une instance de GenerationConfig")
    brief = Brief.from_prompt(prompt)
    if config.max_width is not None:
        # La borne CLI/Web est conjunctive avec celle éventuelle du prompt :
        # la plus stricte gagne, jamais un élargissement silencieux.
        brief = replace(
            brief,
            max_width=(
                min(brief.max_width, config.max_width)
                if brief.max_width is not None else config.max_width
            ),
        )
    if config.min_pieces is not None:
        brief = replace(
            brief,
            min_pieces=(
                max(brief.min_pieces, config.min_pieces)
                if brief.min_pieces is not None else config.min_pieces
            ),
        )
    if config.max_pieces is not None:
        brief = replace(
            brief,
            max_pieces=(
                min(brief.max_pieces, config.max_pieces)
                if brief.max_pieces is not None else config.max_pieces
            ),
        )

    # Les couleurs explicitement demandées ne sont pas du bruit à supprimer.
    # Leur présence sera malgré tout revérifiée sur le modèle compilé.
    config = replace(
        config,
        brickify_options=replace(
            config.brickify_options,
            preserve_colors=brief.colors,
            preserve_symmetry_x=brief.symmetry is True,
        ),
    )
    design_category = (
        _design_category_for(brief) if config.include_templates else None
    )
    # Plan d'allocation des candidats.
    template_plan: list[tuple[int, float]] = []
    llm_count = 0
    if config.include_templates:
        if config.use_llm:
            # Hybride : un gabarit s'il existe + N candidats LLM. Ne pas planifier
            # un échec factice pour robot/unknown ne dégrade pas un LLM qui réussit.
            template_plan = [(0, 1.0)] if design_category is not None else []
            llm_count = config.candidates
        else:
            # Hors ligne : variantes bornées ; certains adaptateurs historiques
            # n'acceptent que leurs dimensions natives et restent à scale 1.
            scales = (
                (1.0,)
                if design_category is None or design_category in _SINGLE_SCALE_TEMPLATES
                else OFFLINE_SCALES
            )
            template_plan = [
                (index, scales[index])
                for index in range(min(config.candidates, len(scales)))
            ]
    else:
        llm_count = config.candidates
    candidates: list[Candidate] = [
        _template_candidate(brief, config, index, scale, design_category)
        for index, scale in template_plan
    ]
    candidates.extend(
        _llm_candidate(brief, config, index) for index in range(llm_count)
    )

    warnings: list[str] = []
    if config.gate_max_pieces and brief.max_pieces is not None:
        candidates.extend(
            _budget_search_candidates(brief, config, candidates, warnings)
        )
    if config.include_templates and config.use_llm and design_category is None:
        warnings.append(
            f"aucun gabarit ne correspond à la catégorie {brief.category!r} : "
            "génération LLM uniquement, catégorie non déduite de la géométrie"
        )
    for candidate in candidates:
        for warning in candidate.metadata.get("warnings", []):
            warnings.append(f"candidat {candidate.id} : {warning}")
        if candidate.error is not None:
            warnings.append(f"candidat {candidate.id} en échec : {candidate.error}")
        evaluation = candidate.evaluation
        if evaluation is not None and not evaluation.get("valid"):
            warnings.append(
                f"candidat {candidate.id} invalide (validity=false) : non retenable"
            )
    if any(candidate.kind == "llm" for candidate in candidates):
        warnings.append(
            "catégorie des candidats LLM non déduite de la géométrie : "
            "category_assessment {ok: None, measured: False, source: 'not_inferred'}"
        )

    best, status, selection_reason = _select(
        candidates,
        warnings,
        optional_failure_ok=not config.use_llm,
        hard_max_pieces=config.gate_max_pieces,
        max_pieces=brief.max_pieces,
    )
    if best is not None and best.evaluation is not None:
        for warning in best.evaluation.get("warnings", []):
            warnings.append(f"candidat retenu {best.id} : {warning}")
    return GenerationResult(
        brief=brief,
        candidates=candidates,
        best=best,
        status=status,
        warnings=warnings,
        selection_reason=selection_reason,
        usage=_aggregate_usage(candidates),
    )


__all__ = [
    "Candidate",
    "GenerationConfig",
    "GenerationResult",
    "MAX_CANDIDATES",
    "MAX_COMPILE_ATTEMPTS",
    "OFFLINE_SCALES",
    "generate_set",
]

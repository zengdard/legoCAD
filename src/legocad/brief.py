"""Brief JSON-friendly extrait déterministement d'une demande en langage naturel.

Le parsing est volontairement une heuristique bornée, sans LLM.  Les champs
``max_*``, ``min_pieces``, ``max_pieces``, ``colors`` et ``symmetry`` sont des
constraintes objectives exploitables par :mod:`legocad.critic`.  Les clauses
« avec » / « sans » sont seulement des *features sémantiques* normalisées :
elles ne sont jamais interprétées comme des preuves géométriques.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any
import unicodedata

from legocad import config

CATEGORIES = frozenset(
    {
        "house",
        "castle",
        "rocket",
        "spaceship",
        "car",
        "train",
        "tree",
        "robot",
        "animal",
        "diorama",
        "brick",
        "unknown",
    }
)

# Les alias sont comparés après suppression des accents et mise en minuscules.
# Le premier nom de catégorie rencontré dans le prompt gagne ; cela évite notamment
# qu'un « château » ou qu'un village contenant une maison soit classé « house ».
_CATEGORY_ALIASES: dict[str, tuple[str, ...]] = {
    "diorama": ("diorama", "village", "ferme", "farm", "scene", "tableau"),
    "castle": (
        "chateau",
        "chateaux",
        "castle",
        "castles",
        "forteresse",
        "fortress",
    ),
    "house": (
        "maison",
        "maisons",
        "house",
        "houses",
        "chalet",
        "villa",
        "cabane",
        "cottage",
        "hut",
        "home",
        "habitation",
    ),
    "rocket": ("fusee", "fusees", "rocket", "rockets", "missile"),
    "spaceship": (
        "vaisseau",
        "vaisseaux",
        "spaceship",
        "spacecraft",
        "space ship",
        "shuttle",
        "navette",
        "classic space",
    ),
    "car": (
        "voiture",
        "voitures",
        "car",
        "cars",
        "automobile",
        "vehicle",
        "vehicule",
        "camion",
        "truck",
        "bus",
    ),
    "train": (
        "train", "trains", "locomotive", "locomotives", "railway", "railroad",
        "caboose", "chemin de fer", "tramway", "tram", "metro", "tgv",
    ),
    "tree": (
        "arbre", "arbres", "sapin", "sapins", "tree", "trees", "pine", "chene",
        "foret", "forest",
    ),
    "robot": ("robot", "robots", "androide", "android", "mecha"),
    "animal": (
        "animal",
        "animals",
        "animaux",
        "canard",
        "duck",
        "oiseau",
        "oiseaux",
        "bird",
        "birds",
        "chat",
        "cat",
        "chien",
        "dog",
        "cheval",
        "horse",
        "poisson",
        "fish",
        "dinosaure",
    ),
    "brick": ("brique", "briques", "brick", "bricks"),
}

# Codes LDraw usuels du catalogue.  Les formes féminines/plurielles sont des
# alias à part entière afin que le parsing reste explicite et reproductible.
_COLOR_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("320", ("rouge fonce", "rouge foncee", "rouges fonces", "rouges foncees",
             "dark red")),
    ("272", ("bleu fonce", "bleue foncee", "bleus fonces", "bleues foncees",
             "dark blue")),
    ("288", ("vert fonce", "verte foncee", "verts fonces", "vertes foncees",
             "dark green")),
    ("43", ("bleu clair", "bleue claire", "bleus clairs", "bleues claires",
            "light blue")),
    ("72", ("gris fonce", "grise foncee", "gris fonces", "grises foncees",
            "dark gray", "dark grey", "anthracite")),
    ("28", ("dark tan", "brun fonce", "brun foncee")),
    ("71", ("gris clair", "grise claire", "light gray", "light grey",
            "gris", "grise", "gris", "grises", "gray", "grey",
            "argente", "argentee", "argentes", "argentees", "silver")),
    ("70", ("marron", "marrons", "brun", "brune", "bruns", "brunes",
            "brown", "reddish brown")),
    ("27", ("vert citron", "verte citron", "lime", "lime green")),
    ("26", ("magenta", "purple", "violet", "violette", "violets", "violettes")),
    ("25", ("orange", "oranges")),
    ("19", ("tan", "beige", "beiges")),
    ("15", ("blanc", "blanche", "blancs", "blanches", "white", "ivoire")),
    ("14", ("jaune", "jaunes", "yellow")),
    ("5", ("rose", "roses", "pink")),
    ("4", ("rouge", "rouges", "red")),
    ("3", ("cyan", "turquoise", "bleu vert", "bleue verte")),
    ("2", ("vert", "verte", "verts", "vertes", "green")),
    ("1", ("bleu marine", "bleue marine", "bleu", "bleue", "bleus", "bleues",
           "blue", "navy")),
    ("0", ("noir", "noire", "noirs", "noires", "black")),
)

_DIMENSION_ALIASES = {
    "max_width": ("largeur", "large", "width", "wide"),
    "max_height": ("hauteur", "haut", "haute", "height", "high", "tall"),
    "max_depth": ("profondeur", "profond", "profonde", "depth", "deep"),
}
_DIMENSION_UNITS = r"(?:studs?|plaques?|plates?|layers?|voxels?)"
_PIECE_UNITS = r"(?:pieces?|parts?|briques?|bricks?)"


def _fold(value: str) -> str:
    """Normalise le texte tout en conservant les fins de clauses ,, ; et ."""
    value = value.lower().replace("œ", "oe").replace("æ", "ae")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = re.sub(r"[^a-z0-9,;.]+", " ", value)
    value = re.sub(r"\s+", " ", value)
    return re.sub(r"\s*([,;.])\s*", r"\1", value).strip()


def _alias_pattern(alias: str) -> str:
    return rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"


def _bounded_prompt(prompt: str) -> str:
    if not isinstance(prompt, str):
        raise TypeError("prompt doit être une chaîne de caractères")
    prompt = prompt.strip()
    if not prompt:
        raise ValueError("prompt ne doit pas être vide")
    # Le parsing et le Brief conservé portent sur exactement le même préfixe.
    return prompt[: config.MAX_PROMPT_CHARS].rstrip()


# Les indicateurs contextuels ne sont jamais suffisants seuls : un moteur de
# générateur, un chariot de supermarché ou un minecart de jeu de construction
# ne doivent pas devenir un train. Surtout, une catégorie explicite ailleurs
# dans le prompt (« robot », « château », « maison ») prévaut sur ces indices.
_TRAIN_ENGINE_CONTEXTS = (
    "wagon", "wagons", "chimney", "cheminee", "boiler", "chaudiere",
    "railway", "railroad", "track", "rails", "rail", "caboose", "minecart",
    "cab", "cabine", "chemin de fer", "tramway", "tram", "metro", "tgv",
)
_TRAIN_TROLLEY_CONTEXTS = (
    "railway", "railroad", "track", "rails", "rail", "chemin de fer",
)


def _contexts(text: str, excluded: frozenset[str] = frozenset()) -> set[str]:
    return {
        alias for alias in _TRAIN_ENGINE_CONTEXTS
        if alias not in excluded and re.search(_alias_pattern(alias), text)
    }


def _contextual_train(text: str) -> bool:
    """Reconnaît le train sans laisser un mot ambigu écraser une catégorie."""
    for alias in ("steam engine", "diesel engine"):
        if re.search(_alias_pattern(alias), text) and _contexts(text):
            return True
    if re.search(_alias_pattern("minecart"), text) and _contexts(
        text, frozenset({"minecart"})
    ):
        return True
    if any(
        re.search(_alias_pattern(alias), text) for alias in ("wagon", "wagons")
    ) and _contexts(text, frozenset({"wagon", "wagons"})):
        # Le wagon ne compte pas sa propre occurrence comme indice rail.
        return True
    if re.search(_alias_pattern("engine"), text) and len(_contexts(text)) >= 2:
        return True
    if re.search(_alias_pattern("trolley"), text) and any(
        re.search(_alias_pattern(alias), text)
        for alias in _TRAIN_TROLLEY_CONTEXTS
    ):
        return True
    return False


def _category(text: str) -> str:
    matches: list[tuple[int, int, int, str]] = []
    priority = {name: index for index, name in enumerate(_CATEGORY_ALIASES)}
    for category, aliases in _CATEGORY_ALIASES.items():
        for alias in aliases:
            for match in re.finditer(_alias_pattern(alias), text):
                matches.append((match.start(), match.end(), priority[category], category))
    if matches:
        # Position d'abord, alias le plus long ensuite, puis ordre de déclaration.
        # Les matches contextuels ci-dessous ne court-circuitent pas ce choix.
        matches.sort(key=lambda item: (item[0], -(item[1] - item[0]), item[2]))
        return matches[0][3]
    return "train" if _contextual_train(text) else "unknown"


def _color_matches(text: str) -> list[tuple[int, int, str]]:
    matches: list[tuple[int, int, str]] = []
    for code, aliases in _COLOR_ALIASES:
        for alias in aliases:
            for match in re.finditer(_alias_pattern(alias), text):
                matches.append((match.start(), match.end(), code))
    matches.sort(key=lambda item: (item[0], -(item[1] - item[0]), item[2]))
    selected: list[tuple[int, int, str]] = []
    for candidate in matches:
        start, end, _code = candidate
        if any(start < other_end and end > other_start
               for other_start, other_end, _ in selected):
            continue
        selected.append(candidate)
    return sorted(selected, key=lambda item: item[0])


_FEATURE_MARKER = re.compile(
    r"(?<![a-z0-9])(avec|with|including|comporte|sans|without|excepte|except|"
    r"no(?!\s+more\s+than))(?![a-z0-9])"
)
_FORBIDDEN_MARKERS = frozenset({"sans", "without", "excepte", "except", "no"})


def _feature_clauses(text: str) -> list[tuple[str, int, int]]:
    """Retourne (marqueur, début, fin) pour chaque clause avec/sans/no."""
    markers = list(_FEATURE_MARKER.finditer(text))
    clauses: list[tuple[str, int, int]] = []
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        punctuation = re.search(r"[,;.]", text[marker.end():end])
        if punctuation:
            end = marker.end() + punctuation.start()
        clauses.append((marker.group(1), marker.end(), end))
    return clauses


def _colors(text: str) -> tuple[str, ...]:
    """Couleurs affirmatives ; les couleurs niées restent dans les features."""
    forbidden_spans = [
        (start, end)
        for marker, start, end in _feature_clauses(text)
        if marker in _FORBIDDEN_MARKERS
    ]
    colors: list[str] = []
    for start, _end, code in _color_matches(text):
        if any(start >= clause_start and start < clause_end
               for clause_start, clause_end in forbidden_spans):
            continue
        colors.append(code)
    return tuple(dict.fromkeys(colors))


def _integer(value: str) -> int:
    return int(value.replace(" ", ""))


def _dimensions(text: str) -> dict[str, int]:
    values: dict[str, int] = {}

    def offer(name: str, raw: str) -> None:
        number = _integer(raw)
        # Plusieurs bornes sont interprétées conjunctivement : la plus stricte gagne.
        if name not in values or number < values[name]:
            values[name] = number

    # Forme compacte : « 20 x 30 x 12 studs » = largeur × hauteur × profondeur.
    triple = re.compile(
        rf"(?<![a-z0-9])(\d+)\s*(?:x|by)\s*(\d+)\s*(?:x|by)\s*(\d+)"
        rf"(?:\s*{_DIMENSION_UNITS})?(?![a-z0-9])"
    )
    for match in triple.finditer(text):
        for name, raw in zip(("max_width", "max_height", "max_depth"), match.groups()):
            offer(name, raw)

    for name, aliases in _DIMENSION_ALIASES.items():
        alias = "(?:" + "|".join(re.escape(item) for item in aliases) + ")"
        qualifier = r"(?:(?:max|maximum|maximal|maximale|maximales)\s+)?"
        patterns = (
            # « large de 16 studs », « hauteur maximale : 30 »
            rf"(?<![a-z0-9]){alias}\s*{qualifier}(?:de|of|en)?\s*(\d+)"
            rf"(?:\s*{_DIMENSION_UNITS})?(?![a-z0-9])",
            # « 16 studs de large », « 30 plaques de haut », « 16 studs wide »
            rf"(?<![a-z0-9])(\d+)\s*{_DIMENSION_UNITS}\s*{qualifier}(?:de|of|en)?\s*{alias}(?![a-z0-9])",
            rf"(?<![a-z0-9])(\d+)\s*(?:de|of|en)\s*{alias}(?![a-z0-9])",
        )
        for pattern in patterns:
            for match in re.finditer(pattern, text):
                offer(name, match.group(1))
    return values


# Alias de dimension réduits à un token, pour les contrôles de contexte des budgets.
_DIMENSION_ALIAS_TOKENS = frozenset(
    alias for aliases in _DIMENSION_ALIASES.values() for alias in aliases
)
# Ce qui colle à une borne sans unité pièce et trahit une dimension : une unité
# stud/plaque ou un alias largeur/hauteur/profondeur, éventuellement introduit
# par « de »/« of »/« en ».  « max 20 studs » ou « 100 de haut » bornent une
# dimension, jamais un nombre de pièces.
_DIMENSION_CONTEXT_AFTER = re.compile(
    rf"\s*(?:(?:de|of|en)\s+)?(?:{_DIMENSION_UNITS}|"
    + "|".join(re.escape(alias) for alias in sorted(_DIMENSION_ALIAS_TOKENS, key=len, reverse=True))
    + r")(?![a-z0-9])"
)
_DIMENSION_TOKEN_BEFORE = re.compile(r"([a-z0-9]+)\s*$")


def _budget_hors_dimension(text: str, match: re.Match[str]) -> bool:
    """Borne *sans* unité pièce : vrai si le contexte immédiat n'est pas une dimension.

    Une unité pièce explicite (« 400 pièces max ») lève toute ambiguïté.  Sans
    elle, la borne n'est un budget que si aucun alias de dimension ne la précède
    immédiatement (« largeur max 20 », « 20 max de large ») et si aucune unité
    stud/plaque ni alias de dimension ne la suit (« max 20 studs », « 100 de
    haut ») : dans ces cas le nombre borne une dimension, pas un nombre de pièces.
    """
    before = _DIMENSION_TOKEN_BEFORE.search(text[: match.start()])
    if before and before.group(1) in _DIMENSION_ALIAS_TOKENS:
        return False
    return _DIMENSION_CONTEXT_AFTER.match(text, match.end()) is None


def _budgets(text: str) -> dict[str, int]:
    values: dict[str, int] = {}
    maximum = r"(?:max|maximum|maximal|maximale|maximales|maximaux|au\s+maximum)"
    minimum = r"(?:min|minimum|minimal|minimale|minimales|minimaux|au\s+minimum)"

    def offer(name: str, raw: str, *, lowest: bool) -> None:
        number = _integer(raw)
        if name not in values or (number < values[name] if lowest else number > values[name]):
            values[name] = number

    # « entre 100 et 400 pièces » : l'unité pièce est obligatoire, donc le
    # contexte est non ambigu et aucun contrôle supplémentaire n'est requis.
    between = re.compile(
        rf"(?<![a-z0-9])entre\s+(?P<lower>\d+)\s+et\s+(?P<upper>\d+)"
        rf"\s*{_PIECE_UNITS}(?![a-z0-9])"
    )
    for match in between.finditer(text):
        offer("min_pieces", match.group("lower"), lowest=False)
        offer("max_pieces", match.group("upper"), lowest=True)

    # Groupe « num » = la borne ; groupe « units » = l'unité pièce, obligatoire
    # ou optionnelle selon la forme (absent des formes « 400 max » / « 100 min »).
    patterns: tuple[tuple[str, str, bool], ...] = (
        # Le lookbehind évite de lire le « moins de » de « au moins de » comme
        # un maximum en plus du minimum.
        ("max_pieces", rf"(?<![a-z0-9])(?<!au )moins\s+de\s+(?P<num>\d+)(?:\s*(?P<units>{_PIECE_UNITS}))?(?![a-z0-9])", True),
        ("max_pieces", rf"(?<![a-z0-9])(?P<num>\d+)\s*(?P<units>{_PIECE_UNITS})\s*{maximum}(?![a-z0-9])", True),
        ("max_pieces", rf"(?<![a-z0-9])(?P<num>\d+)\s*{maximum}(?![a-z0-9])", True),
        ("max_pieces", rf"(?<![a-z0-9])(?:jusqu\s+a|pas\s+plus\s+de|au\s+maximum(?:\s+de)?|maximum(?:\s+de)?|max|no\s+more\s+than|at\s+most|up\s+to|under|less\s+than)\s+(?P<num>\d+)(?:\s*(?P<units>{_PIECE_UNITS}))?(?![a-z0-9])", True),
        ("min_pieces", rf"(?<![a-z0-9])au\s+moins\s+(?:de\s+)?(?P<num>\d+)(?:\s*(?P<units>{_PIECE_UNITS}))?(?![a-z0-9])", False),
        ("min_pieces", rf"(?<![a-z0-9])(?P<num>\d+)\s*(?P<units>{_PIECE_UNITS})\s*{minimum}(?![a-z0-9])", False),
        ("min_pieces", rf"(?<![a-z0-9])(?P<num>\d+)\s+{minimum}(?![a-z0-9])", False),
        ("min_pieces", rf"(?<![a-z0-9])(?:au\s+minimum(?:\s+de)?|minimum(?:\s+de|\s+of)?|min|at\s+least)\s+(?P<num>\d+)(?:\s*(?P<units>{_PIECE_UNITS}))?(?![a-z0-9])", False),
    )
    for name, pattern, lowest in patterns:
        for match in re.finditer(pattern, text):
            # Règle structurelle : une borne n'est retenue que si elle porte une
            # unité pièce explicite, ou si son contexte immédiat n'est pas une
            # dimension — sinon « largeur max 20 studs » deviendrait un budget.
            if match.groupdict().get("units") is None and not _budget_hors_dimension(text, match):
                continue
            offer(name, match.group("num"), lowest=lowest)
    return values


def _symmetry(text: str) -> bool | None:
    negative = (
        r"asym\w*",
        r"non\s+symetr\w*",
        r"pas\s+symetr\w*",
        r"sans\s+symetr\w*",
        r"not\s+symmetr\w*",
        r"no\s+symmetry",
        r"without\s+symmetry",
    )
    if any(re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", text) for pattern in negative):
        return False
    positive = (
        r"symetr\w*",
        r"symmetr\w*",
        r"mirrored",
        r"mirror\s+symmetry",
        r"mirror\s+x",
        r"en\s+miroir",
        r"des\s+deux\s+cotes",
        r"both\s+sides",
    )
    if any(re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", text) for pattern in positive):
        return True
    return None


_OBJECTIVE_TAIL = re.compile(
    rf"(?:\s+(?:et|and))?\s*"
    rf"(?:moins\s+de\b|au\s+moins\b|pas\s+plus\s+de\b|jusqu\s+a\b|"
    rf"no\s+more\s+than\b|at\s+least\b|at\s+most\b|less\s+than\b|under\b|up\s+to\b|"
    rf"au\s+minimum\b|au\s+maximum\b|entre\s+\d+\s+et\b|"
    rf"min\b|minimum\b|max\b|maximum\b|"
    rf"\d+\s*(?:{_PIECE_UNITS}|{_DIMENSION_UNITS}|max\b|maximum\b|min\b|"
    rf"minimum\b|au\s+minimum\b|au\s+maximum\b)|"
    rf"largeur\b|large\b|width\b|wide\b|hauteur\b|haut\b|height\b|"
    rf"profondeur\b|depth\b|deep\b|symetr\w*\b|symmetr\w*\b|asym\w*\b|"
    rf"non\s+symetr\w*\b|pas\s+symetr\w*\b|no\s+symmetr\w*\b|not\s+symmetr\w*\b)"
)
_LEADING_ARTICLE = re.compile(
    r"^(?:un|une|des|du|de|le|la|les|the|a|an|some|several)\s+"
)


def _feature_token(segment: str) -> str:
    segment = _LEADING_ARTICLE.sub("", segment.strip())
    return re.sub(r"[^a-z0-9]+", "_", segment).strip("_")


def _features(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Extrait les clauses explicites, sans déduire de features implicites."""
    required: list[str] = []
    forbidden: list[str] = []
    for marker, start, end in _feature_clauses(text):
        destination = forbidden if marker in _FORBIDDEN_MARKERS else required
        clause = text[start:end]
        tail = _OBJECTIVE_TAIL.search(clause)
        if tail:
            clause = clause[: tail.start()]
        # « et » / « and » séparent des features, pas les nombres ou couleurs.
        segments = re.split(r"\s+(?:et|and)\s+", clause)
        for segment in segments:
            if not segment.strip():
                continue
            if destination is required:
                # Les couleurs affirmatives ont déjà leur champ objectif dédié.
                for color_start, color_end, _code in reversed(_color_matches(segment)):
                    segment = segment[:color_start] + " " + segment[color_end:]
            # Dans une clause interdite, la couleur reste dans le token brut :
            # « sans toit rouge » ne perd ainsi aucune information.
            segment = re.sub(r"\s+", " ", segment).strip()
            token = _feature_token(segment)
            if not token:
                continue
            if token in {"symmetry", "symetrie", "symmetrique", "symetrique"}:
                continue
            destination.append(token)
    return (
        tuple(dict.fromkeys(required)),
        tuple(dict.fromkeys(forbidden)),
    )


def _feature_tuple(values: tuple[str, ...], field: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{field} doit être un tuple de chaînes")
    normalized: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError(f"{field} doit contenir uniquement des chaînes")
        token = _feature_token(_fold(value))
        if not token:
            raise ValueError(f"{field} ne doit pas contenir de feature vide")
        normalized.append(token)
    return tuple(dict.fromkeys(normalized))


@dataclass(slots=True)
class Brief:
    """Contraintes objectives et features sémantiques d'une demande.

    Les dimensions largeur/profondeur sont en studs ; la hauteur suit l'axe Y
    de :class:`legocad.voxel.VoxelGrid` (studs ou plaques selon la demande).
    ``symmetry=None`` signifie « non précisé », ``True`` exige la symétrie X et
    ``False`` une asymétrie X explicite.
    """

    prompt: str
    category: str = "unknown"
    colors: tuple[str, ...] = ()
    max_width: int | None = None
    max_height: int | None = None
    max_depth: int | None = None
    min_pieces: int | None = None
    max_pieces: int | None = None
    required_features: tuple[str, ...] = ()
    forbidden_features: tuple[str, ...] = ()
    symmetry: bool | None = None

    def __post_init__(self) -> None:
        self.prompt = _bounded_prompt(self.prompt)
        if self.category not in CATEGORIES:
            raise ValueError(f"category inconnue : {self.category!r}")

        if isinstance(self.colors, (str, bytes)):
            raise ValueError("colors doit être un tuple de codes LDraw")
        colors: list[str] = []
        for code in self.colors:
            if isinstance(code, bool) or not isinstance(code, (str, int)):
                raise ValueError("chaque couleur doit être un code LDraw numérique")
            normalized = str(code)
            if not normalized.isdigit():
                raise ValueError(f"code couleur LDraw invalide : {code!r}")
            colors.append(normalized)
        self.colors = tuple(dict.fromkeys(colors))

        for name in ("max_width", "max_height", "max_depth"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 1 <= value <= config.MAX_DIM
            ):
                raise ValueError(f"{name} doit être un entier entre 1 et {config.MAX_DIM}")
        for name in ("min_pieces", "max_pieces"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 1
            ):
                raise ValueError(f"{name} doit être un entier strictement positif")
        if (
            self.min_pieces is not None
            and self.max_pieces is not None
            and self.min_pieces > self.max_pieces
        ):
            raise ValueError("min_pieces ne peut pas dépasser max_pieces")

        self.required_features = _feature_tuple(self.required_features, "required_features")
        self.forbidden_features = _feature_tuple(self.forbidden_features, "forbidden_features")
        if self.symmetry is not None and not isinstance(self.symmetry, bool):
            raise ValueError("symmetry doit être True, False ou None")

    @classmethod
    def from_prompt(cls, prompt: str) -> "Brief":
        """Extrait un brief déterministe, sans réseau ni modèle de langage.

        Un prompt trop long est tronqué à ``config.MAX_PROMPT_CHARS`` avant
        tout parsing.  Les features sont des tokens snake_case accentués supprimés ;
        elles restent sémantiques et ne deviennent jamais des checks objectifs.
        """
        bounded = _bounded_prompt(prompt)
        text = _fold(bounded)
        required, forbidden = _features(text)
        return cls(
            prompt=bounded,
            category=_category(text),
            colors=_colors(text),
            **_dimensions(text),
            **_budgets(text),
            required_features=required,
            forbidden_features=forbidden,
            symmetry=_symmetry(text),
        )

    def to_dict(self) -> dict[str, Any]:
        """Retourne une vue uniquement composée de types sérialisables en JSON."""
        return {
            "prompt": self.prompt,
            "category": self.category,
            "colors": list(self.colors),
            "max_width": self.max_width,
            "max_height": self.max_height,
            "max_depth": self.max_depth,
            "min_pieces": self.min_pieces,
            "max_pieces": self.max_pieces,
            "required_features": list(self.required_features),
            "forbidden_features": list(self.forbidden_features),
            "symmetry": self.symmetry,
        }

    def guidance(self) -> str:
        """Texte à injecter dans un prompt LLM, en séparant les deux natures de contraintes."""
        objective: list[str] = []
        if self.colors:
            objective.append("couleurs LDraw requises : " + ", ".join(self.colors))
        dimensions = [
            f"{name}={value}"
            for name, value in (
                ("largeur", self.max_width),
                ("hauteur", self.max_height),
                ("profondeur", self.max_depth),
            )
            if value is not None
        ]
        if dimensions:
            objective.append("dimensions maximales : " + ", ".join(dimensions))
        if self.min_pieces is not None:
            objective.append(f"budget minimal : {self.min_pieces} pièces")
        if self.max_pieces is not None:
            objective.append(f"budget maximal : {self.max_pieces} pièces")
        if self.symmetry is True:
            objective.append("symétrie selon X requise")
        elif self.symmetry is False:
            objective.append("asymétrie selon X requise")

        lines = [f"Catégorie cible : {self.category}."]
        lines.append(
            "Contraintes objectives : "
            + ("; ".join(objective) if objective else "aucune contrainte mesurable supplémentaire")
            + "."
        )
        lines.append(
            "Features sémantiques requises (non vérifiables objectivement) : "
            + (", ".join(self.required_features) if self.required_features else "aucune extraite")
            + "."
        )
        lines.append(
            "Features sémantiques interdites (non vérifiables objectivement) : "
            + (", ".join(self.forbidden_features) if self.forbidden_features else "aucune extraite")
            + "."
        )
        lines.append(
            "Ne déclare pas une feature sémantique vérifiée sans preuve géométrique dédiée."
        )
        return "\n".join(lines)


__all__ = ["Brief", "CATEGORIES"]

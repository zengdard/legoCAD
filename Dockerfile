# legoCAD — génération de sets LEGO constructibles
#
# Image durcie : utilisateur non-root, dépendances installées depuis
# requirements.txt (maintenu à la racine du dépôt), pas de bytecode écrit.
# Le pipeline volume -> briques -> notice ne dépend que de la bibliothèque
# standard (plus Pillow pour les images). LeoCAD et la bibliothèque LDraw
# sont optionnels : sans eux, le serveur utilise le rendu SVG isométrique.
#
#   docker build -t legocad .
#   docker run -p 127.0.0.1:8000:8000 -e DEEPSEEK_API_KEY=sk-... legocad
#
# La bibliothèque LDraw (~615 Mo) n'est pas incluse dans l'image : monte-la
# en lecture seule si tu veux importer des modèles LDraw arbitraires.
# parts_index_cache.json est inclus pour la recherche hors catalogue. La pose
# d'une pièce arbitraire hors catalogue exige aussi ses .dat : monter la
# bibliothèque en lecture seule. Les IDs du runtime sont dans le package.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LEGOCAD_NO_RENDER=1 \
    HOME=/tmp

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libjpeg62-turbo zlib1g \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Utilisateur non-root + seuls répertoires inscriptibles (montés en volume
# à l'exécution ; le reste du système de fichiers est en read_only).
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin legocad \
    && mkdir -p out/web out/uploads models \
    && chown -R legocad:legocad /app/out /app/models

USER legocad

EXPOSE 8000
CMD ["python3", "web/server.py", "--host", "0.0.0.0", "--port", "8000"]

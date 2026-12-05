#!/usr/bin/env bash
# Instala labview-mcp-linux:
#   1. descarga el motor pylabview del release oficial de Zühlke labview-mcp (MIT)
#   2. crea el entorno Python (.venv) con Pillow >= 12.1 y el SDK de MCP
#   3. genera los VIs auxiliares (helpers/*.vi)
#   4. (opcional, --register) registra el servidor en Claude Code
set -euo pipefail

ZUEHLKE_VERSION="${ZUEHLKE_VERSION:-v3.3.6}"
ZIP_URL="https://github.com/Zuehlke/labview-mcp/releases/download/${ZUEHLKE_VERSION}/labview-mcp.zip"
HERE="$(cd "$(dirname "$0")" && pwd)"
ENGINE="$HERE/engine"

echo "==> Motor pylabview de Zühlke labview-mcp ${ZUEHLKE_VERSION}"
if [[ -f "$ENGINE/scripts/aixml-pylabview/aixml2vi.py" && -d "$ENGINE/helpers-src" \
      && -f "$ENGINE/scripts/generate_labview_doc.py" \
      && "${1:-}" != "--force-engine" ]]; then
    echo "    ya existe en engine/ (usa --force-engine para descargarlo otra vez)"
else
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT
    curl -fsSL --retry 3 -o "$TMP/labview-mcp.zip" "$ZIP_URL"
    mkdir -p "$TMP/zip"
    unzip -q "$TMP/labview-mcp.zip" -d "$TMP/zip"
    BIN="$(dirname "$(find "$TMP/zip" -path '*/bin/scripts/aixml-pylabview/aixml2vi.py' | head -1)")"
    BIN="${BIN%/scripts/aixml-pylabview}"
    [[ -d "$BIN" ]] || { echo "No se encontró bin/ en el zip" >&2; exit 1; }
    rm -rf "$ENGINE"
    # El motor espera esta disposición: REPO/pylabview/app, REPO/scripts/..., REPO/docs
    mkdir -p "$ENGINE/pylabview" "$ENGINE/scripts"
    cp -r "$BIN/pylabview/app" "$ENGINE/pylabview/"
    cp -r "$BIN/scripts/aixml-pylabview" "$BIN/scripts/aixml-skeletons" "$ENGINE/scripts/"
    cp "$BIN/scripts/aixml_lint.py" "$ENGINE/scripts/"
    cp -r "$BIN/docs" "$ENGINE/"
    # lvheap.py localiza la raíz de pylabview buscando este archivo (en Windows es un .cmd)
    : > "$ENGINE/pylabview/pylabview.cmd"
    # Los documentos vienen con finales de línea de Windows
    find "$ENGINE/docs" "$ENGINE/scripts/aixml-skeletons" -type f \( -name '*.md' -o -name '*.tsv' -o -name '*.xml' \) \
        -exec sed -i 's/\r$//' {} +
    # Auxiliares originales que build_helpers.py adapta
    mkdir -p "$HERE/vendor"
    cp "$BIN/scripts/lvai_run_and_read_typed.xml" "$BIN/scripts/lvai_exec_state.xml" "$HERE/vendor/"
    # Fuente AIXML de TODOS los VIs auxiliares de Zühlke (clases, iconos, diagrama, ...)
    mkdir -p "$ENGINE/helpers-src"
    cp "$BIN"/scripts/lv*.xml "$ENGINE/helpers-src/"
    sed -i 's/\r$//' "$ENGINE"/helpers-src/*.xml
    # Lector del private data de un .lvclass, sin LabVIEW
    cp "$BIN/scripts/pylv-class-privatedata.py" "$ENGINE/scripts/"
    # Generador de la documentación Word (python-docx + Chrome sin ventana para los diagramas)
    cp "$BIN/scripts/generate_labview_doc.py" "$ENGINE/scripts/"
    find "$TMP/zip" -maxdepth 2 -name LICENSE -exec cp {} "$HERE/vendor/LICENSE-labview-mcp" \; || true
    echo "    instalado en engine/"
fi

echo "==> Entorno Python (.venv)"
if [[ ! -x "$HERE/.venv/bin/python" ]]; then
    python3 -m venv "$HERE/.venv"
fi
"$HERE/.venv/bin/pip" install -q --upgrade pip
"$HERE/.venv/bin/pip" install -q -r "$HERE/requirements.txt"

echo "==> VIs auxiliares"
"$HERE/.venv/bin/python" "$HERE/build_helpers.py"

if [[ " $* " == *" --register "* ]]; then
    echo "==> Registrando en Claude Code (ámbito usuario)"
    claude mcp add -s user labview-linux -- "$HERE/.venv/bin/python" "$HERE/server.py"
else
    echo
    echo "Para registrarlo en Claude Code:"
    echo "  claude mcp add -s user labview-linux -- \"$HERE/.venv/bin/python\" \"$HERE/server.py\""
fi
echo "Listo."

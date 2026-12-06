#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ "$(uname -s)" != "Darwin" ]; then
  echo "setup-macos.sh 只能在 macOS 上运行" >&2
  exit 1
fi

PYTHON=${PYTHON:-python3}
"$PYTHON" -c 'import sys; assert sys.version_info >= (3, 10), "MicToAgent requires Python 3.10+"'
if [ ! -x "$ROOT/.venv/bin/python" ]; then
  "$PYTHON" -m venv "$ROOT/.venv"
fi
"$ROOT/.venv/bin/python" -m pip install -r "$ROOT/requirements.txt"
"$ROOT/.venv/bin/python" "$ROOT/scripts/download_models.py"

TEMPLATE="$ROOT/packaging/macos/MicToAgent.app"
APP="$ROOT/build/MicToAgent.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$TEMPLATE/Contents/Info.plist" "$APP/Contents/Info.plist"
cp "$ROOT/icon-src.png" "$APP/Contents/Resources/icon-src.png"
"$ROOT/.venv/bin/python" - "$ROOT" "$TEMPLATE" "$APP" <<'PY'
from pathlib import Path
import shlex
import sys

root, template, app = map(Path, sys.argv[1:])
launcher = (template / "Contents" / "MacOS" / "launcher").read_text(encoding="utf-8")
launcher = launcher.replace("__MICTOAGENT_ROOT__", shlex.quote(str(root)))
target = app / "Contents" / "MacOS" / "launcher"
target.write_text(launcher, encoding="utf-8")
target.chmod(0o755)
PY

mkdir -p "$HOME/Applications"
ln -sfn "$APP" "$HOME/Applications/MicToAgent.app"

if [ "${1:-}" = "--autostart" ]; then
  "$ROOT/.venv/bin/python" - "$ROOT" <<'PY'
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]) / "voice-bridge"))
from runtime_state import set_autostart

set_autostart(True)
PY
fi

cat <<EOF
安装完成：$HOME/Applications/MicToAgent.app

双击即可启动。首次使用请在系统设置中允许：
1. 麦克风（语音识别）
2. 输入监听（全局右 Ctrl）
3. 辅助功能（当前会话与发送按钮）
4. 自动化 / Apple Events（浏览器和 Codex 会话）

启动后长按右 Ctrl 说话，点按切换常听。
EOF

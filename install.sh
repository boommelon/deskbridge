#!/bin/sh
# Installs deskbridge for the current user:
#   curl -fsSL https://raw.githubusercontent.com/boommelon/deskbridge/main/install.sh | sh
set -e
REPO=${DESKBRIDGE_REPO:-https://github.com/boommelon/deskbridge.git}
DIR=${DESKBRIDGE_DIR:-$HOME/.local/share/deskbridge}
command -v python3 >/dev/null || { echo "deskbridge 需要 python3" >&2; exit 1; }
command -v git >/dev/null || sudo -n apt-get install -y -q git
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull -q --ff-only; else git clone -q --depth 1 "$REPO" "$DIR"; fi
mkdir -p "$HOME/.local/bin"
ln -sf "$DIR/bin/deskbridge" "$HOME/.local/bin/deskbridge"
echo "已安装：$HOME/.local/bin/deskbridge"
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "提示：~/.local/bin 不在 PATH 里，运行 export PATH=\"\$HOME/.local/bin:\$PATH\" 或重新登录" ;;
esac
echo "下一步：deskbridge setup"

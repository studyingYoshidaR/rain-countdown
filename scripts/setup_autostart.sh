#!/usr/bin/env bash
# alert_weather の自動起動(systemd userサービス)とデスクトップショートカットを設定する。
# Raspberry Pi OS(Bookworm)のデスクトップセッション向け。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [ -x "$PROJECT_ROOT/.venv/bin/python" ]; then
    PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"
else
    PYTHON_BIN="$(command -v python3)"
fi
echo "使用する Python: $PYTHON_BIN"

UNIT_DIR="$HOME/.config/systemd/user"
mkdir -p "$UNIT_DIR"
# WantedByの変更(旧: graphical-session.target)に伴う古いシンボリックリンクが
# 残らないよう、unitファイルを書き換える前に一旦disableしておく。
systemctl --user disable wx-app.service >/dev/null 2>&1 || true
sed \
    -e "s#{{PROJECT_ROOT}}#$PROJECT_ROOT#g" \
    -e "s#{{PYTHON_BIN}}#$PYTHON_BIN#g" \
    "$PROJECT_ROOT/systemd/wx-app.service.template" > "$UNIT_DIR/wx-app.service"

systemctl --user daemon-reload
systemctl --user enable --now wx-app.service
echo "wx-app.service を登録・起動しました。"
echo "  状態確認: systemctl --user status wx-app.service"
echo "  ログ確認: journalctl --user -u wx-app.service -f"

# wx-app.service は WantedBy=default.target で、デスクトップへのログインなしでも
# 起動できる設計(--nogui)。ログアウト後もuserサービスが動き続けるよう linger を有効化する。
loginctl enable-linger "$(whoami)" 2>/dev/null || echo "警告: linger の有効化に失敗しました。手動で 'loginctl enable-linger $(whoami)' を実行してください。"
echo "linger を有効化しました(ログインなしでも wx-app.service が起動します)。"

if ! command -v zenity >/dev/null 2>&1; then
    echo "警告: zenity が見つかりません。「降雨アラート終了」ショートカットの選択ダイアログに必要です。"
    echo "  インストール: sudo apt install zenity"
fi

DESKTOP_DIR="$HOME/Desktop"
mkdir -p "$DESKTOP_DIR"
sed \
    -e "s#{{PYTHON_BIN}}#$PYTHON_BIN#g" \
    "$PROJECT_ROOT/scripts/wx-toggle.desktop.template" > "$DESKTOP_DIR/wx-toggle.desktop"
chmod +x "$DESKTOP_DIR/wx-toggle.desktop"
echo "デスクトップショートカットを作成しました: $DESKTOP_DIR/wx-toggle.desktop"

sed \
    -e "s#{{PYTHON_BIN}}#$PYTHON_BIN#g" \
    "$PROJECT_ROOT/scripts/wx-quit.sh.template" > "$PROJECT_ROOT/scripts/wx-quit.sh"
chmod +x "$PROJECT_ROOT/scripts/wx-quit.sh"

sed \
    -e "s#{{PROJECT_ROOT}}#$PROJECT_ROOT#g" \
    "$PROJECT_ROOT/scripts/wx-quit.desktop.template" > "$DESKTOP_DIR/wx-quit.desktop"
chmod +x "$DESKTOP_DIR/wx-quit.desktop"
echo "デスクトップショートカットを作成しました: $DESKTOP_DIR/wx-quit.desktop"

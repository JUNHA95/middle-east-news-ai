"""현재 Python과 프로젝트 경로로 Claude Desktop의 middle-east-news 서버 설정을 등록하거나 갱신한다."""

import json
import os
import platform
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path


def get_config_path():
    system = platform.system()

    if system == "Windows":
        return (
            Path(os.environ["APPDATA"])
            / "Claude"
            / "claude_desktop_config.json"
        )

    if system == "Darwin":
        return (
            Path.home()
            / "Library"
            / "Application Support"
            / "Claude"
            / "claude_desktop_config.json"
        )

    raise RuntimeError(f"Unsupported OS: {system}")


def main():
    # 1. 현재 실행 환경을 사용해 Claude에서도 같은 Python으로 서버를 시작한다.
    root = Path(__file__).resolve().parents[1]
    python_path = Path(sys.executable)
    config_path = get_config_path()

    if not (root / "mcp_server" / "server.py").is_file():
        raise RuntimeError("MCP server file not found.")

    if not config_path.parent.is_dir():
        raise RuntimeError("Install and launch Claude Desktop first.")

    # 2. 기존 설정이 잘못된 경우 빈 설정으로 덮어쓰지 않는다.
    config = {}

    if config_path.exists():
        config = json.loads(
            config_path.read_text(encoding="utf-8-sig")
        )

    if not isinstance(config, dict):
        raise ValueError("Invalid Claude configuration.")

    servers = config.setdefault("mcpServers", {})

    if not isinstance(servers, dict):
        raise ValueError("Invalid mcpServers configuration.")

    # 3. 다른 서버는 유지하고 같은 이름의 서버 항목만 등록하거나 교체한다.
    server_config = {
        "command": str(python_path),
        "args": ["-m", "mcp_server.server"],
        "env": {
            "PYTHONPATH": str(root),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        },
    }

    if servers.get("middle-east-news") == server_config:
        print("Configuration already up to date.")
        return

    servers["middle-east-news"] = server_config

    # 4. 설정이 달라진 경우에만 기존 파일을 백업한다.
    if config_path.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup = config_path.with_suffix(f".json.{stamp}.bak")
        shutil.copy2(config_path, backup)
        print(f"Backup: {backup}")

    # 5. 쓰기 도중 실패해도 원본이 남도록 임시 파일을 완성한 뒤 교체한다.
    temp_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=config_path.parent,
            delete=False,
        ) as temp:
            temp_path = Path(temp.name)
            json.dump(config, temp, ensure_ascii=False, indent=2)
            temp.write("\n")

        os.replace(temp_path, config_path)

    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

    print(f"OS: {platform.system()}")
    print(f"Project: {root}")
    print(f"Python: {python_path}")
    print(f"Config: {config_path}")
    print("MCP setup completed.")
    print("Restart Claude Desktop.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        sys.exit(1)

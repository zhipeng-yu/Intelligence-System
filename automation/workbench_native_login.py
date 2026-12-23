"""Run the registered Codex login in the dedicated preview or production home."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from .workbench_desktop import cli_environment, installed_cli
from .workbench_native_session import check_home, dedicated_home


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("target", choices=["preview", "production"])
    parser.add_argument("--login", action="store_true")
    args = parser.parse_args()
    home = dedicated_home()
    if args.target == "preview":
        home = home.parent / "preview" / "codex"
    check_home(home)
    cli = installed_cli()
    with tempfile.TemporaryDirectory() as folder:
        task = Path(folder)
        env = dict(cli_environment(task), CODEX_HOME=str(home))
        # Never copy, print or parse credentials, device codes or login URLs.
        def attempt(*command):
            return subprocess.run([cli, "login", *command], cwd=task, env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                                  timeout=360).returncode == 0
        if not attempt("status") and args.login:
            print("请在系统浏览器中完成官方 ChatGPT 登录。", flush=True)
            try:
                attempt()
            except subprocess.TimeoutExpired:
                pass
        ok = attempt("status")
        print("专用登录就绪。" if ok else "专用登录未就绪。")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

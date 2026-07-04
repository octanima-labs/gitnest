import subprocess
from pathlib import Path

from confease import Confease

APP_NAME = 'gtr'

CONF = Confease(
    f"~/.config/{APP_NAME}/conf.yaml",
    APP_DIR="~/Apps",
)


def _cmd(command: str, **kwargs):
    return subprocess.run(command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)


def _check_file_ext(path: str | Path, ext: str | list[str] | None) -> bool:
    if ext is None:
        return True
    if not isinstance(ext, list):
        ext = [ext]
    return any(Path(path).name.lower().endswith(item.lower()) for item in ext)


def install(path: str | Path):
    path = Path(path)
    print(f"[*] Installing {path.name}")
    if _check_file_ext(path, ['.tar', '.tgz', '.tar.gz']):
        install_tar(path)
    elif _check_file_ext(path, ['.exe', '.msi']):
        install_windows(path)
    elif _check_file_ext(path, '.zip'):
        install_zip(path)
    elif _check_file_ext(path, ['.appimage', '.app']):
        install_appimage(path)
    else:
        print(f"[-] Unknown file extension: {path.name}. Manual installation required")


def install_tar(path: str | Path, add_to_path: bool = True):
    # Extracting package contents
    _cmd(f"tar xzf {path}", cwd=CONF.get('APP_DIR'))
    if add_to_path:
        # Add extracted path to PATH env variable
        pass
    # rm `tar` file


def install_windows(path: str | Path):
    # .exe and .msi
    pass


def install_zip(path: str | Path):
    pass


def install_appimage(path: str | Path):
    pass

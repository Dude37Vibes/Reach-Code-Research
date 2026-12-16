"""Where Reach's program and data live. The launcher sets REACH_HOME and REACH_DATA from the install; the defaults
below are for running straight from a source folder.
  REACH_HOME   the program folder (this file is in <home>\\app)
  REACH_DATA   the data folder: chats and settings (reach-data), notebooks, models, backups, logs"""
import os

APP = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("REACH_HOME") or os.path.dirname(APP)
ROOT = os.environ.get("REACH_DATA") or os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "Reach")
DATA = os.path.join(ROOT, "reach-data")          # accounts, chats (reach.db), memory, pages, skills, keys, logs
NOTEBOOK = os.path.join(ROOT, "notebook")
BACKUPS = os.environ.get("REACH_BACKUP_DEST") or os.path.join(ROOT, "backups")
SETTINGS = os.path.join(ROOT, "settings")         # server.ini, webui-config.json
TEMPLATES = os.path.join(os.path.dirname(APP), "templates")   # beside app\ in the same version folder
SANDBOX = os.path.join(os.path.dirname(APP), "sandbox")


def docker_exe():
    """Docker Desktop's docker.exe, or the one on PATH."""
    import shutil
    d = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Docker", "Docker", "resources", "bin", "docker.exe")
    return d if os.path.exists(d) else (shutil.which("docker") or d)


DOCKER = docker_exe()

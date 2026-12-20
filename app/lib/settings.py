"""App identity and look. Data and model settings live in `incident_rag.config`."""
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]

APP_NAME = "Incident Analyst"
APP_DESCRIPTION = "Finds similar past ServiceNow incidents and answers questions about them."
APP_AUTHOR = "Dinesh Velhal"  # shown in the footer; empty = no footer
APP_AUTHOR_URL = "https://www.linkedin.com/in/dineshvelhal/"
try:
    APP_VERSION = version("incident-rag")
except PackageNotFoundError:
    APP_VERSION = "dev"

# Absolute paths, because the app is started from the project root and not from this folder.
LOGO_IMAGE = str(APP_DIR / "images" / "logo.svg")  # open sidebar
LOGO_ICON_IMAGE = str(APP_DIR / "images" / "logo_icon.svg")  # collapsed sidebar and browser tab
LOGO_SIZE = 44

LOG_LEVEL = "INFO"
LOG_FORMAT = "[%(asctime)s][%(levelname)s][%(name)-20s:%(lineno)4d] %(message)s"

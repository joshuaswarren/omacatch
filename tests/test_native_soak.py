"""Coverage contract for the native real-service soak harness."""
from pathlib import Path
import subprocess


REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "native" / "bench" / "soak-check.sh"


def test_native_soak_script_exists_and_parses():
    assert SCRIPT.is_file()
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_native_soak_script_uses_sandboxed_real_service():
    text = SCRIPT.read_text()
    for required in [
        "server/omacatch_sync.py",
        "seed-sync-state.py",
        "mktemp -d",
        "--example soak_check",
        "--notes",
        "--self-test",
    ]:
        assert required in text

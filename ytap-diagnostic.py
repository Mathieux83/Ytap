"""Diagnostic Ytap Windows : candidats mpv, pipe IPC, clavier.

Lancer depuis le repo Ytap :  uv run python ytap-diagnostic.py
(placer ce fichier dans le dossier du repo)
"""

import subprocess
import sys
import time
import traceback

sys.path.insert(0, ".")
from ytap import utils


def test_mpv_candidates():
    print("=== Test 1 : candidats mpv + IPC ===")
    candidates = utils.get_mpv_candidates()
    print("candidats:", candidates)
    url = utils.get_video_url("dQw4w9WgXcQ")
    print("url ok:", bool(url))
    if not url:
        return
    for mpv_path in candidates:
        print(f"\n--- {mpv_path} ---")
        try:
            version = subprocess.run(
                [mpv_path, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            print("version:", (version.stdout or version.stderr).splitlines()[:2])
        except Exception:
            traceback.print_exc()
        ipc_path = utils._mpv_ipc_path()
        command = utils._build_mpv_command(mpv_path, ipc_path, url)
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **utils._no_window_kwargs(),
        )
        try:
            driver = utils._MpvDriver.connect(ipc_path, process)
            print("IPC connecte + handshake OK")
            for i in range(3):
                state = driver.poll_state()
                print(
                    f"  poll {i}: pos={state.position} dur={state.duration} "
                    f"paused={state.paused} ended={state.ended}"
                )
                time.sleep(1)
            driver.toggle_pause()
            time.sleep(0.5)
            state = driver.poll_state()
            print(f"  apres pause: pos={state.position} paused={state.paused}")
            driver.quit()
            print("mpv exit:", process.wait(timeout=5))
            driver.close()
        except Exception:
            traceback.print_exc()
            process.kill()


def test_keys():
    print("\n=== Test 2 : clavier (15 secondes) ===")
    print("Appuie sur Espace, q, les fleches... Ctrl+C pour finir.")
    read_key, close_keys = utils._make_key_reader()
    print("read_key:", read_key)
    if read_key is None:
        print("Aucun lecteur clavier (stdin/stdout pas un terminal ?)")
        return
    deadline = time.time() + 15
    try:
        while time.time() < deadline:
            key = read_key()
            if key is not None:
                print("touche:", repr(key))
            time.sleep(0.05)
    except KeyboardInterrupt:
        print("Ctrl+C recu")
    finally:
        if close_keys is not None:
            close_keys()
    print("Test clavier termine")


if __name__ == "__main__":
    test_mpv_candidates()
    test_keys()

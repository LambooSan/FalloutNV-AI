from __future__ import annotations

import argparse
import asyncio
import faulthandler
import logging
import sys
import webbrowser
from pathlib import Path

from .config import load_config
from .runtime import Flags, Runtime, roles_in_use
from .server import serve
from .web import LogBuffer, Status, start as start_web


def main() -> None:
    # Subcommands that don't start the companion itself.
    if len(sys.argv) > 1 and sys.argv[1] == "relay":
        from .relay import main as relay

        relay(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "token":
        from .remote import new_token

        print(new_token())  # for server.token in config.yaml
        return
    parser = argparse.ArgumentParser(prog="fnvai", description="FNVAI companion process",
                                     epilog="Also: 'fnvai relay --server HOST --token TOKEN' connects this computer's "
                                            "game to a companion elsewhere; 'fnvai token' makes a session token.")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--mock", action="store_true", help="answer without a model (plumbing test)")
    parser.add_argument("--no-voice", action="store_true", help="skip microphone and speech recognition")
    parser.add_argument("--no-tts", action="store_true", help="NPCs reply in text only")
    parser.add_argument("--no-vision", action="store_true", help="NPCs don't look at the game")
    args = parser.parse_args()

    # A crash in native code (CUDA, the audio driver, ctranslate2) ends the process with no traceback:
    # this prints every thread's Python stack and the Windows exception code first.
    faulthandler.enable()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log_buffer = LogBuffer()
    logging.getLogger().addHandler(log_buffer)
    for noisy in ("TTS", "fsspec", "httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # dxcam logs every Desktop Duplication access loss (fullscreen switches) as a warning; vision
    # reports a missing frame itself.
    logging.getLogger("dxcam").setLevel(logging.ERROR)

    flags = Flags(mock=args.mock, no_voice=args.no_voice, no_tts=args.no_tts, no_vision=args.no_vision)
    runtime = Runtime.build(load_config(args.config), flags)
    config = runtime.config
    if config.web.enabled:
        runtime.status = Status(config, args.config.resolve(), roles_in_use(config, flags), runtime.voice,
                                runtime.speech, log_buffer)
        if start_web(runtime.status, config.web.host, config.web.port) and config.web.open_browser:
            webbrowser.open(f"http://{config.web.host}:{config.web.port}")
    log = logging.getLogger("fnvai")
    try:
        asyncio.run(serve(runtime, args.config))
        log.warning("companion stopped: the server returned")
    except KeyboardInterrupt:
        log.info("companion stopped: Ctrl+C (or a console interrupt)")
    except BaseException:
        log.exception("companion stopped by an error")
        raise
    finally:
        runtime.close()


if __name__ == "__main__":
    main()

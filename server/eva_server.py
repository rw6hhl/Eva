import argparse
import asyncio
import logging
import sys
import webbrowser

from eva.config import load_config
from eva.console import text_loop
from eva.core import EvaCore
from eva.hub import Hub
from eva.http_api import start_web
from eva.ws_server import serve_forever


async def amain(args):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("eva")
    cfg = load_config(args.config)
    log.info("Загружаю модели (GigaAM, Piper TTS)...")
    core = await asyncio.to_thread(EvaCore, cfg)
    try:
        ok, names = await asyncio.to_thread(core.llm.check)
        if ok:
            log.info("Ollama: модель %s на месте", core.llm.model)
        else:
            log.warning("Ollama: модель %s не найдена. Доступны: %s", core.llm.model, ", ".join(names) or "нет")
    except Exception as exc:
        log.warning("Ollama недоступна (%s). Проверьте, что приложение Ollama запущено.", exc)
    log.info("Модели загружены.")

    async def _warmup():
        try:
            await asyncio.to_thread(core.synthesize, "Привет, я Ева.")
            log.info("TTS прогрет.")
        except Exception:
            log.exception("Прогрев TTS не удался")
        try:
            await asyncio.to_thread(core.synthesize, "Hello, I am Eva.")
            log.info("TTS: английская модель прогрета.")
        except Exception:
            log.exception("Прогрев английского TTS не удался")
        try:
            await asyncio.to_thread(core.llm.warmup)
            log.info("LLM прогрет.")
        except Exception as exc:
            log.warning("Прогрев LLM не удался: %s", exc)

    warmup_task = asyncio.create_task(_warmup())

    try:
        core.plugs.start_polling()
    except Exception:
        log.exception("Не удалось запустить опрос розеток")
    try:
        core.vision.start_preview()
    except Exception:
        log.exception("Не удалось запустить поток камеры")

    hub = Hub()
    hub.bind_loop(asyncio.get_running_loop())
    if args.mode != "voice":
        from eva.voice_pc import PcVoice
        pc_voice = PcVoice(core, cfg)
        core.pc_voice = pc_voice

        def _voice_mode_cb(mode):
            if mode == "pc":
                if not pc_voice.start():
                    return pc_voice.status().get("error") or "не удалось открыть микрофон компьютера"
            else:
                pc_voice.stop()
            return None

        core._voice_mode_cb = _voice_mode_cb
    else:
        core.voice_mode = "pc"
    httpd = start_web(core, hub, cfg)
    web_cfg = cfg.get("web", {})
    web_url = "http://%s:%d/" % (web_cfg.get("host", "127.0.0.1"), int(web_cfg.get("port", 8003)))
    if args.open and httpd is not None:
        await asyncio.to_thread(webbrowser.open, web_url)

    if args.mode == "text":
        task = asyncio.create_task(serve_forever(core, cfg, hub))
        await asyncio.to_thread(text_loop, core, cfg, args.play)
        task.cancel()
        return
    if args.mode == "voice":
        from eva.voice_pc import run_voice_pc
        ws_task = asyncio.create_task(serve_forever(core, cfg, hub))
        try:
            await run_voice_pc(core, cfg)
        finally:
            ws_task.cancel()
        return
    await serve_forever(core, cfg, hub)


def main():
    parser = argparse.ArgumentParser(description="Сервер «Ева» — голосовой помощник на ESP32-S3")
    parser.add_argument("--mode", choices=["ws", "text", "voice"], default="ws", help="ws — ждать ESP32; text — текстовый ввод; voice — микрофон ПК")
    parser.add_argument("--play", action="store_true", help="в текстовом режиме озвучивать ответ через динамики ПК")
    parser.add_argument("--open", action="store_true", help="открыть веб-панель в браузере при запуске")
    parser.add_argument("--config", default=None, help="путь к config.json")
    args = parser.parse_args()
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        print("Остановлено.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

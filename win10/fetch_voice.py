import os
import sys
import urllib.request

HOST = "https://huggingface.co/rhasspy/piper-voices/resolve/main"


def download(url, dest):
    tmp = dest + ".part"
    print("Скачиваю:", url)
    req = urllib.request.Request(url, headers={"User-Agent": "EvaInstaller/0.1"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
    os.replace(tmp, dest)
    print("  сохранено:", dest, os.path.getsize(dest), "байт")


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    target = os.path.abspath(os.path.join(here, "..", "server", "models", "piper"))
    os.makedirs(target, exist_ok=True)
    voice = sys.argv[1] if len(sys.argv) > 1 else "ru_RU-irina-medium"
    parts = voice.split("-")
    locale = parts[0]
    name = parts[1]
    quality = parts[2] if len(parts) > 2 else "medium"
    lang = locale.split("_")[0]
    base = "%s/%s/%s/%s/%s/%s" % (HOST, lang, locale, name, quality, voice)
    for ext in (".onnx", ".onnx.json"):
        dest = os.path.join(target, voice + ext)
        if os.path.exists(dest) and os.path.getsize(dest) > 1024:
            print("Уже есть:", dest)
            continue
        download(base + ext, dest)
    print("Голос Piper готов:", voice)
    return 0


if __name__ == "__main__":
    sys.exit(main())

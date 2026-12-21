"""Проверка и установка обновлений «Евы» с GitHub (git fetch/merge, сохранение данных пользователя)."""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

log = logging.getLogger("eva.update")

DATA_FILES = ("config.json", "people.json", "plugs.json", "qa.json", "unknown.json", "cough_train.json")
SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _git(root, args, timeout=120, strip=True):
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    kwargs = {
        "cwd": root,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(["git"] + list(args), **kwargs)
    except FileNotFoundError:
        return 127, "", "git не найден в PATH"
    except subprocess.TimeoutExpired:
        return 124, "", "git не ответил за %d с" % int(timeout)
    out = p.stdout or ""
    err = p.stderr or ""
    if strip:
        out, err = out.strip(), err.strip()
    return p.returncode, out, err


def _find_root(start=None):
    """Корень git-репозитория (папка D:\\Умная камера)."""
    start = start or SERVER_ROOT
    rc, out, err = _git(start, ["rev-parse", "--show-toplevel"], timeout=20)
    if rc != 0 or not out:
        return None
    return os.path.normpath(out.splitlines()[0].strip())


def _version_from_text(text):
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text or "")
    return m.group(1) if m else ""


def _local_version():
    try:
        with open(os.path.join(SERVER_ROOT, "eva", "__init__.py"), "r", encoding="utf-8") as f:
            return _version_from_text(f.read())
    except Exception:
        return ""


def _short(sha):
    return (sha or "")[:7]


def _status_lines(root):
    rc, out, _ = _git(root, ["-c", "core.quotepath=false", "status", "--porcelain"], timeout=30, strip=False)
    if rc != 0:
        return []
    return [ln.rstrip("\r\n") for ln in out.splitlines() if ln.strip()]


def check_update(root=None):
    """Проверяет GitHub (git fetch origin main) без изменения рабочей папки."""
    root = root or _find_root()
    if not root:
        return {"ok": False, "error": "Папка программы не является git-репозиторием"}
    rc, branch, err = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=20)
    if rc != 0:
        return {"ok": False, "error": "git: " + (err or "не удалось определить ветку")}
    rc, cur_sha, err = _git(root, ["rev-parse", "HEAD"], timeout=20)
    if rc != 0:
        return {"ok": False, "error": "git: " + (err or "не удалось определить коммит")}
    rc, out, err = _git(root, ["fetch", "origin", "main"], timeout=90)
    if rc != 0:
        return {"ok": False, "error": "Не удалось связаться с GitHub: " + (err or out or "ошибка git fetch")}
    rc, rem_sha, err = _git(root, ["rev-parse", "origin/main"], timeout=20)
    if rc != 0:
        return {"ok": False, "error": "git: " + (err or "не найдена ветка origin/main")}
    rc, cnt, _ = _git(root, ["rev-list", "--left-right", "--count", "HEAD...origin/main"], timeout=20)
    ahead, behind = 0, 0
    if rc == 0 and cnt:
        parts = cnt.split()
        if len(parts) >= 2:
            try:
                ahead, behind = int(parts[0]), int(parts[1])
            except ValueError:
                pass
    rel_init = os.path.relpath(os.path.join(SERVER_ROOT, "eva", "__init__.py"), root).replace("\\", "/")
    rc, init_text, _ = _git(root, ["show", "origin/main:" + rel_init], timeout=20)
    remote_version = _version_from_text(init_text) if rc == 0 else ""
    rc, msg, _ = _git(root, ["log", "-1", "--pretty=%s", "origin/main"], timeout=20)
    remote_message = msg.splitlines()[0] if rc == 0 and msg else ""
    dirty = _status_lines(root)
    return {
        "ok": True,
        "branch": branch,
        "current_version": _local_version(),
        "remote_version": remote_version,
        "current_commit": _short(cur_sha),
        "remote_commit": _short(rem_sha),
        "ahead": ahead,
        "behind": behind,
        "update_available": behind > 0,
        "local_ahead": ahead > 0 and behind == 0,
        "diverged": ahead > 0 and behind > 0,
        "up_to_date": ahead == 0 and behind == 0,
        "remote_message": remote_message,
        "dirty": bool(dirty),
    }


def _deep_merge(base, override):
    """Новые значения по умолчанию (base) + сохранённые пользователем (override); словари сливаются рекурсивно."""
    if not isinstance(base, dict) or not isinstance(override, dict):
        return override
    out = dict(base)
    for k, v in override.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _allowed_dirty(root, status_lines):
    """Допустимые локальные изменения перед обновлением — только файлы данных пользователя."""
    allowed = set()
    for name in DATA_FILES:
        rel = os.path.relpath(os.path.join(SERVER_ROOT, name), root).replace("\\", "/")
        allowed.add(rel)
    bad = []
    for ln in status_lines:
        code = ln[:2]
        path = ln[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        path = path.strip('"').replace("\\", "/")
        if code == "??":
            continue
        if path not in allowed:
            bad.append(path)
    return bad


def apply_update(root=None):
    """Скачивает последнюю версию с GitHub, сохраняя данные пользователя, и возвращает результат."""
    root = root or _find_root()
    chk = check_update(root)
    if not chk.get("ok"):
        return chk
    if chk["diverged"]:
        return {"ok": False, "error": "Локальная и удалённая версии разошлись (коммитов впереди: %d, на GitHub новее: %d). Нужно ручное обновление." % (chk["ahead"], chk["behind"])}
    if not chk["update_available"]:
        if chk["up_to_date"]:
            return {"ok": True, "updated": False, "message": "Установлена последняя версия V%s." % chk["current_version"]}
        if chk["local_ahead"]:
            return {"ok": True, "updated": False, "message": "Локальная версия V%s новее, чем на GitHub (впереди на %d коммитов)." % (chk["current_version"], chk["ahead"])}
        return {"ok": True, "updated": False, "message": "Обновление не требуется."}
    if chk.get("branch") != "main":
        return {"ok": False, "error": "Обновление возможно только в ветке main (сейчас «%s»)." % chk.get("branch")}
    dirty = _status_lines(root)
    bad = _allowed_dirty(root, dirty)
    if bad:
        return {"ok": False, "error": "Есть локальные изменения кода — обновление отменено, чтобы их не потерять: " + ", ".join(bad[:5])}
    old_version = chk["current_version"]
    old_commit = chk["current_commit"]
    backup_dir = tempfile.mkdtemp(prefix="eva_update_backup_")
    backed = set()
    for name in DATA_FILES:
        src = os.path.join(SERVER_ROOT, name)
        if os.path.exists(src):
            try:
                shutil.copy2(src, os.path.join(backup_dir, name))
                backed.add(name)
            except Exception as exc:
                log.warning("Не удалось сохранить %s: %s", name, exc)
    try:
        old_req = open(os.path.join(SERVER_ROOT, "requirements.txt"), "r", encoding="utf-8").read()
    except Exception:
        old_req = ""
    rc, out, err = _git(root, ["checkout", "--", "."], timeout=60)
    if rc != 0:
        return {"ok": False, "error": "Не удалось очистить локальные изменения: " + (err or out)}
    rc, out, err = _git(root, ["merge", "--ff-only", "origin/main"], timeout=120)
    if rc != 0:
        for name in backed:
            try:
                shutil.copy2(os.path.join(backup_dir, name), os.path.join(SERVER_ROOT, name))
            except Exception:
                pass
        return {"ok": False, "error": "Не удалось применить обновление (git merge): " + (err or out)}
    warning = ""
    try:
        new_req = open(os.path.join(SERVER_ROOT, "requirements.txt"), "r", encoding="utf-8").read()
    except Exception:
        new_req = old_req
    req_installed = False
    if new_req != old_req:
        try:
            p = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", os.path.join(SERVER_ROOT, "requirements.txt"), "--disable-pip-version-check", "-q"],
                cwd=SERVER_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            if p.returncode == 0:
                req_installed = True
            else:
                warning = "Зависимости не установлены: " + ((p.stderr or p.stdout or "").strip().splitlines()[-1:] or ["ошибка pip"])[0]
        except Exception as exc:
            warning = "Зависимости не установлены: %s" % exc
    for name in DATA_FILES:
        src = os.path.join(backup_dir, name)
        dst = os.path.join(SERVER_ROOT, name)
        if name not in backed or not os.path.exists(src):
            continue
        if name == "config.json":
            try:
                with open(src, "r", encoding="utf-8") as f:
                    old_cfg = json.load(f)
                with open(dst, "r", encoding="utf-8") as f:
                    new_cfg = json.load(f)
                merged = _deep_merge(new_cfg, old_cfg)
                with open(dst, "w", encoding="utf-8") as f:
                    json.dump(merged, f, ensure_ascii=False, indent=2)
            except Exception as exc:
                log.warning("Не удалось слить config.json (%s) — восстанавливаю сохранённый", exc)
                try:
                    shutil.copy2(src, dst)
                except Exception:
                    pass
        else:
            try:
                shutil.copy2(src, dst)
            except Exception as exc:
                log.warning("Не удалось восстановить %s: %s", name, exc)
    rc, new_sha, _ = _git(root, ["rev-parse", "HEAD"], timeout=20)
    new_version = _local_version()
    log.info("Обновление установлено: V%s → V%s (%s)", old_version, new_version, _short(new_sha))
    return {
        "ok": True,
        "updated": True,
        "old_version": old_version,
        "new_version": new_version,
        "old_commit": old_commit,
        "new_commit": _short(new_sha),
        "backup_dir": backup_dir,
        "requirements_installed": req_installed,
        "warning": warning,
        "message": "Обновление установлено: V%s → V%s" % (old_version, new_version),
    }

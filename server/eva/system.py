import json
import logging
import os
import subprocess
import sys

log = logging.getLogger("eva.system")

_HELPER = r'''
import json, os, signal, subprocess, sys, time
pid = int(sys.argv[1])
cwd = sys.argv[2]
args = json.loads(sys.argv[3])
delay = float(sys.argv[4])
time.sleep(delay)
try:
    os.kill(pid, signal.SIGTERM)
except Exception:
    pass
time.sleep(1.5)
log = open(os.path.join(cwd, "scratch", "server_run.log"), "ab")
err = open(os.path.join(cwd, "scratch", "server_run.err"), "ab")
subprocess.Popen([sys.executable, "-u"] + args, cwd=cwd, stdout=log, stderr=err, stdin=subprocess.DEVNULL, close_fds=True)
'''


def schedule_restart(delay=1.0):
    """Перезагрузка сервера «Ева»: отдельный процесс ждёт, завершает текущий и запускает новый."""
    try:
        cwd = os.getcwd()
        args = list(sys.argv)
        if args and not os.path.isabs(args[0]):
            args[0] = os.path.abspath(args[0])
        flags = 0
        if hasattr(subprocess, "DETACHED_PROCESS"):
            flags |= subprocess.DETACHED_PROCESS
        if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            flags |= subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            [sys.executable, "-c", _HELPER, str(os.getpid()), cwd, json.dumps(args, ensure_ascii=False), str(delay)],
            creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True,
        )
        log.info("Запрошена перезагрузка сервера (PID %d) через %.1f с", os.getpid(), float(delay))
        return True
    except Exception:
        log.exception("Не удалось запланировать перезагрузку сервера")
        return False

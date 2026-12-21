"""Нажатие кнопок в окнах Windows через UI Automation (PowerShell + UIAutomationClient).

Python находит окна-кандидаты по Win32 (pc_ctl.enum_visible_windows) и передаёт их hwnd
в PowerShell-скрипт: так UI Automation видит и обычные окна (Chrome…), и окна UWP/WinUI.
"""

import json
import logging
import os
import subprocess
import tempfile

log = logging.getLogger("eva.uia")

_PS_SCRIPT = r'''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'
try {
  $argsPath = $args[0]
  $cfg = [System.IO.File]::ReadAllText($argsPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
  Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
  Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32U {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
}
"@
  $AE = [System.Windows.Automation.AutomationElement]
  $T = [System.Windows.Automation.TreeScope]
  function Norm([string]$s) { return (($s -replace '\s+', ' ').Trim().ToLower()) }
  $target = Norm ([string]$cfg.name)
  $mode = [string]$cfg.action
  $types = @(
    [System.Windows.Automation.ControlType]::Button,
    [System.Windows.Automation.ControlType]::CheckBox,
    [System.Windows.Automation.ControlType]::RadioButton,
    [System.Windows.Automation.ControlType]::MenuItem,
    [System.Windows.Automation.ControlType]::TabItem,
    [System.Windows.Automation.ControlType]::Hyperlink,
    [System.Windows.Automation.ControlType]::SplitButton,
    [System.Windows.Automation.ControlType]::ListItem,
    [System.Windows.Automation.ControlType]::TreeItem
  )
  $conds = @()
  foreach ($ct in $types) { $conds += (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $ct)) }
  $cond = New-Object System.Windows.Automation.OrCondition([System.Windows.Automation.Condition[]]$conds)
  $wcond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, [System.Windows.Automation.ControlType]::Window)

  function Collect($el, $limit) {
    if ($null -eq $el) { return @() }
    $res = @()
    try { $found = @($el.FindAll($T::Descendants, $cond)) } catch { return @() }
    foreach ($f in $found) {
      try {
        $ct = $f.Current.ControlType.ProgrammaticName
        if ($ct -eq 'ControlType.ListItem' -or $ct -eq 'ControlType.TreeItem') { continue }
        $n = [string]$f.Current.Name
        if ($n) { $res += $n; if ($res.Count -ge $limit) { break } }
      } catch {}
    }
    return $res
  }

  function CollectDeep($el, $limit) {
    $res = @(Collect $el $limit)
    if ($res.Count -gt 0) { return $res }
    # UWP/WinUI: кнопки могут быть внутри дочерних окон
    $sub = @()
    try { $sub = @($el.FindAll($T::Children, $wcond)) } catch { $sub = @() }
    foreach ($s in $sub) {
      $part = @(Collect $s $limit)
      foreach ($p in $part) { if ($res.Count -lt $limit) { $res += $p } }
    }
    return $res
  }

  if ($mode -eq 'list') {
    $names = @()
    $winName = ''
    foreach ($h in @($cfg.hwnds)) {
      try {
        $el = $AE::FromHandle([IntPtr][int64]$h)
        if ($null -eq $el) { continue }
        if (-not $winName) { try { $winName = [string]$el.Current.Name } catch {} }
        $part = @(CollectDeep $el 120)
        foreach ($p in $part) { if ($names.Count -lt 120) { $names += $p } }
        if ($names.Count -ge 120) { break }
      } catch {}
    }
    $out = @{ ok = $true; buttons = @($names); window = $winName }
    Write-Output ($out | ConvertTo-Json -Compress)
    exit 0
  }

  function ClickEl($f) {
    $used = 'none'
    try {
      $p = $null
      if ($f.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) { $p.Invoke(); $used = 'Invoke' }
      elseif ($f.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$p)) { $p.Toggle(); $used = 'Toggle' }
      elseif ($f.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $p.Select(); $used = 'Select' }
      elseif ($f.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$p)) { $p.Expand(); $used = 'Expand' }
      else {
        $r = $f.Current.BoundingRectangle
        if ($r.Width -gt 0 -and $r.Height -gt 0) {
          $x = [int]($r.X + $r.Width / 2); $y = [int]($r.Y + $r.Height / 2)
          [Win32U]::SetCursorPos($x, $y) | Out-Null
          Start-Sleep -Milliseconds 80
          [Win32U]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
          [Win32U]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
          $used = 'MouseClick'
        } else { return 'err:' + 'элемент не поддерживает нажатие' }
      }
      return $used
    } catch {
      return 'err:' + $_.Exception.Message
    }
  }

  function FindIn($el) {
    if ($null -eq $el) { return $null }
    $found = @()
    $mx = [int]$cfg.maxitems
    if ($mx -gt 0) {
      # Вкладка браузера «Ева»: первое совпадение (кнопки страницы, а не кнопки вкладок других сайтов)
      try { $found = @($el.FindAll($T::Descendants, $cond)) } catch { $found = @() }
      foreach ($f in $found) {
        try {
          $ct = $f.Current.ControlType.ProgrammaticName
          if ($ct -eq 'ControlType.ListItem' -or $ct -eq 'ControlType.TreeItem') { continue }
          $n = Norm ([string]$f.Current.Name)
          if (-not $n) { continue }
          if ($n -eq $target -or ($target.Length -ge 4 -and $n.Contains($target))) { return @{ ranked = @($f); exact = ($n -eq $target) } }
        } catch {}
      }
      return $null
    }
    try { $found = @($el.FindAll($T::Descendants, $cond)) } catch { $found = @() }
    if ($found.Count -eq 0) {
      # UWP/WinUI (Параметры, лента Блокнота): элементы внутри дочерних Window
      $sub = @()
      try { $sub = @($el.FindAll($T::Children, $wcond)) } catch { $sub = @() }
      $all = @()
      foreach ($s in $sub) {
        $inner = @()
        try { $inner = @($s.FindAll($T::Descendants, $cond)) } catch { $inner = @() }
        foreach ($x in $inner) { $all += $x }
        if ($inner.Count -eq 0) {
          $sub2 = @()
          try { $sub2 = @($s.FindAll($T::Children, $wcond)) } catch { $sub2 = @() }
          foreach ($s2 in $sub2) {
            try { $x2 = @($s2.FindAll($T::Descendants, $cond)); foreach ($x in $x2) { $all += $x } } catch {}
          }
        }
      }
      $found = $all
    }
    $exact = @(); $partial = @()
    foreach ($f in $found) {
      try {
        $ct = $f.Current.ControlType.ProgrammaticName
        if ($ct -eq 'ControlType.ListItem' -or $ct -eq 'ControlType.TreeItem') { continue }
        $n = Norm ([string]$f.Current.Name)
        if (-not $n) { continue }
        if ($n -eq $target) { $exact += $f }
        elseif ($target.Length -ge 4 -and $n.Contains($target)) { $partial += $f }
      } catch {}
    }
    if ($exact.Count -eq 0 -and $partial.Count -eq 0) { return $null }
    $ranked = @($exact) + @($partial)
    return @{ ranked = $ranked; exact = ($exact.Count -gt 0) }
  }

  $hit = $null; $hitWin = ''; $lastErr = $null
  foreach ($h in @($cfg.hwnds)) {
    $el = $null
    try { $el = $AE::FromHandle([IntPtr][int64]$h) } catch { $el = $null }
    if ($null -eq $el) { continue }
    $wn = ''
    try { $wn = [string]$el.Current.Name } catch { $wn = '' }
    $res = FindIn $el
    if (-not $res) { continue }
    foreach ($f in $res.ranked) {
      $used = ClickEl $f
      if (-not $used.StartsWith('err:')) { $hit = @{ el = $f; used = $used; win = $wn }; break }
      $lastErr = @{ el = $f; used = $used; win = $wn }
    }
    if ($hit) { break }
  }
  if (-not $hit) {
    if ($lastErr) {
      $out = @{ ok = $false; error = ([string]$lastErr.used).Substring(4); name = [string]$lastErr.el.Current.Name; window = [string]$lastErr.win }
    } else {
      $out = @{ ok = $false; error = ('Кнопка «' + [string]$cfg.name + '» не найдена'); window = '' }
    }
    Write-Output ($out | ConvertTo-Json -Compress)
    exit 0
  }
  $out = @{ ok = $true; name = [string]$hit.el.Current.Name; window = [string]$hit.win; method = [string]$hit.used; type = $hit.el.Current.ControlType.ProgrammaticName }
  Write-Output ($out | ConvertTo-Json -Compress)
  exit 0
} catch {
  $out = @{ ok = $false; error = $_.Exception.Message }
  Write-Output ($out | ConvertTo-Json -Compress)
}
'''


def _powershell():
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def _run(cfg, timeout=25):
    tmpdir = tempfile.mkdtemp(prefix="eva_uia_")
    ps_path = os.path.join(tmpdir, "uia.ps1")
    args_path = os.path.join(tmpdir, "args.json")
    with open(ps_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(_PS_SCRIPT)
    with open(args_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    kwargs = {"capture_output": True, "timeout": timeout}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run([_powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path, args_path], **kwargs)
    out = (p.stdout or b"").decode("utf-8", errors="replace").strip()
    lines = [ln for ln in out.splitlines() if ln.strip()]
    for ln in reversed(lines):
        try:
            return json.loads(ln)
        except Exception:
            continue
    err = (p.stderr or b"").decode("utf-8", errors="replace").strip()
    return {"ok": False, "error": err or out or "UI Automation не ответил"}


def _norm_title(s):
    return " ".join(str(s or "").replace("ё", "е").replace("Ё", "Е").split()).lower()


def _windows_for(query="", exclude_multitool=False):
    """Окна-кандидаты по имени (Win32-список): [{hwnd, title}] в порядке приоритета."""
    try:
        from . import pc_ctl
        wins = pc_ctl.enum_visible_windows()
    except Exception:
        log.exception("Не удалось перечислить окна")
        wins = []
    q = _norm_title(query)
    picked = []
    if not q:
        fg = [w for w in wins if w.get("fg")]
        rest = [w for w in wins if not w.get("fg")]
        picked = fg + rest
        if exclude_multitool:
            picked = [w for w in picked if "мультитул" not in _norm_title(w.get("title")) and "multitool" not in _norm_title(w.get("title"))]
    else:
        scored = []
        for w in wins:
            t = _norm_title(w.get("title"))
            sc = 0
            if t == q:
                sc = 100
            elif t.startswith(q):
                sc = 80
            elif q in t:
                sc = 60
            elif q in _norm_title(w.get("class")):
                sc = 30
            if sc:
                scored.append((sc, w))
        scored.sort(key=lambda x: -x[0])
        picked = [w for _, w in scored]
        # Окна UWP/ленты: у одного заголовка бывает несколько hwnd (ApplicationFrameWindow + CoreWindow) — пробуем все
        seen_titles = {_norm_title(w.get("title")) for w in picked}
        for w in wins:
            t = _norm_title(w.get("title"))
            if t in seen_titles and w not in picked:
                picked.append(w)
    return picked[:12]


def click_button(name, window="", timeout=25):
    """Нажимает кнопку (или пункт меню/вкладку) с указанным именем в активном или заданном окне.

    Если окно не указано и активное окно — браузер (панель Евы), берётся только первое совпадение,
    чтобы не нажать кнопку вкладки другого сайта с похожим названием.
    """
    name = (name or "").strip()
    if not name:
        return False, "не указано имя кнопки"
    try:
        from . import pc_ctl
        fg = pc_ctl.foreground_window() or {}
    except Exception:
        fg = {}
    fg_title = _norm_title(fg.get("title"))
    fg_is_browser = bool(fg_title) and ("chrome" in fg_title or "google chrome" in fg_title or "edge" in fg_title) and ("ева" in fg_title or "монитор" in fg_title)
    wins = _windows_for(window, exclude_multitool=not (window or "").strip())
    if not wins:
        return False, ("окно «%s» не найдено" % window) if window else "не найдено подходящих окон"
    try:
        res = _run({"action": "click", "name": name, "window": window or "", "hwnds": [int(w["hwnd"]) for w in wins],
                    "maxitems": 1 if (fg_is_browser and not (window or "").strip()) else 0}, timeout=timeout)
    except Exception as exc:
        log.exception("Ошибка UI Automation")
        return False, str(exc)
    if res.get("ok"):
        w = res.get("window") or ""
        log.info("UI Automation: нажата кнопка «%s» (окно «%s», способ %s)", res.get("name"), w, res.get("method"))
        return True, res
    return False, res.get("error") or "кнопка не найдена"


def list_buttons(window="", timeout=25):
    """Список названий кнопок в активном окне (или в окне с указанным названием)."""
    wins = _windows_for(window)
    if not wins:
        if window:
            return {"ok": False, "error": "окно «%s» не найдено" % window, "buttons": []}
        return {"ok": True, "window": "", "buttons": []}
    try:
        res = _run({"action": "list", "window": window or "", "hwnds": [int(w["hwnd"]) for w in wins]}, timeout=timeout)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "buttons": []}
    if res.get("ok"):
        buttons = res.get("buttons") or []
        if isinstance(buttons, str):
            buttons = [buttons]
        win = res.get("window") or ""
        if not win:
            win = wins[0].get("title") or ""
        return {"ok": True, "window": win, "buttons": buttons}
    return {"ok": False, "error": res.get("error") or "не удалось получить список кнопок", "buttons": []}

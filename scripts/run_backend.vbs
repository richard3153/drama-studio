' Drama Studio backend autostart - hidden console, no window, idempotent.
' Invoked by scheduled task DramaStudio-Backend (wscript.exe, window style 0)
' and re-invoked every minute as a poor-man's watchdog: if 8766 already answers
' it exits immediately, so it never fights with a live process for the port.
' Why: running the 26GB Ideogram 4 fp8 pair on an 8G card (weight offload to RAM)
' has twice taken the uvicorn process down mid-generation with no Python
' traceback and no Windows Application Error event - the queue then sits on
' "running" until someone restarts by hand.
'
' 2026-11-28: Do NOT use WMI process queries to detect "starting up".
' From a scheduled-task wscript context that query hung for 5 minutes
' (task stuck Running, later per-minute triggers dropped by IgnoreNew,
' backend never came up). Use the file timestamp instead: exit if a trigger
' lands within the marker grace window. The loser of two concurrent
' triggers does not become a zombie instance either.
Option Explicit

Dim sh, fso, base, logPath, marker, http, cmd

base = "D:\WFMJ\drama-studio\backend"
logPath = base & "\uvicorn_out.log"
marker = base & "\_backend_starting.lock"

Function IsUp()
  Dim h
  On Error Resume Next
  Set h = CreateObject("MSXML2.XMLHTTP")
  h.Open "GET", "http://127.0.0.1:8766/api/system", False
  h.Send
  IsUp = (Err.Number = 0 And h.Status = 200)
  Err.Clear
  On Error GoTo 0
End Function

Function PortBusy()
  ' Only check whether the port is listening; do not care if it answers fast.
  Dim e
  On Error Resume Next
  Set e = sh.Exec("cmd /c netstat -ano -p TCP | findstr LISTENING | findstr :8766")
  PortBusy = (Trim(e.StdOut.ReadAll()) <> "")
  Err.Clear
  On Error GoTo 0
End Function

Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

If IsUp() Then
  WScript.Quit 0
End If

' 2026-12-29 (P45 incident): a live-but-busy backend must not be treated as dead.
' During image/video generation the uvicorn event loop is held by a synchronous
' task and /api/system may take hundreds of ms to several seconds to answer;
' IsUp() then returns false and the watchdog spawns a new instance every minute.
' The new instance fails to bind 8766 and exits, but during its startup it marks
' leftover running tasks as interrupted - a live task gets killed once a minute
' by our own watchdog (P45 first-frame batch hung three times, stuck at s2).
' Port listening = an instance is alive -> exit now, do not run startup logic.
If PortBusy() Then
  WScript.Quit 0
End If

If fso.FileExists(marker) Then
  If DateDiff("s", fso.GetFile(marker).DateLastModified, Now) < 45 Then
    WScript.Quit 0
  End If
End If

' Touch the marker (rewrite content if it exists; mtime refreshes).
Dim f
Set f = fso.OpenTextFile(marker, 2, True)
f.Write Now
f.Close

' Rotate the log once it exceeds 8MB so it does not grow forever.
If fso.FileExists(logPath) Then
  If fso.GetFile(logPath).Size > 8 * 1024 * 1024 Then
    fso.MoveFile logPath, base & "\uvicorn_out.log.old"
  End If
End If

sh.CurrentDirectory = base
sh.Run "cmd /c .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8766 >> uvicorn_out.log 2>> uvicorn_err.log", 0, False

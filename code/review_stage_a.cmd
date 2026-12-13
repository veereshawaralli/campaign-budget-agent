@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Use the prepared interpreter and libraries regardless of PATH and working directory.
set "PY=C:\Python314\python.exe"
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
if not exist "%PY%" (
    echo Missing C:\Python314\python.exe. Restore the prepared interpreter. 1>&2
    exit /b 2
)
pushd "%ROOT%" || exit /b 2
set "PYTHONHOME="
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH=%ROOT%\.phase-work\phase4a\sdk;%ROOT%\.phase-work\decoder;%ROOT%\.phase-work\ocr;%ROOT%\code"
for %%D in ("%ROOT%\.phase-work\phase4a\sdk" "%ROOT%\.phase-work\decoder" "%ROOT%\.phase-work\ocr") do (
    if not exist "%%~D\" (
        echo Missing local dependency directory "%%~D". Restore the preparation environment. 1>&2
        popd
        exit /b 2
    )
)
rem Check actual package readability. Directory existence alone missed owner-only metadata.
"%PY%" -B -c "import sys,importlib.metadata as m; print('Review interpreter',sys.executable); print('WinRT runtime',m.version('winrt-runtime')); from winrt.windows.media.ocr import OcrEngine" 2>nul
if errorlevel 1 (
    echo Cannot read the local WinRT runtime metadata or load OCR. Check .phase-work\ocr permissions. 1>&2
    popd
    exit /b 2
)
"%PY%" -B "%ROOT%\code\gemini_pilot.py" review
set "review_result=%ERRORLEVEL%"
rem Diagnose only. Never pick another fingerprint, change a form, or replace the exit code.
if not "%review_result%"=="0" call :diagnose
popd
exit /b %review_result%

:diagnose
rem Build a read-only diagnostic for the current run. Restrict filenames to trace pairs.
set "CHECK=import gemini_pilot as g, re, sys; b=g.BASE/'offline'/'baseline'; "
set "CHECK=%CHECK%p=b/g.runner.fingerprint(g.DATA,{},'baseline'); s=g.directory(g.read(g.CONFIG)); "
set "CHECK=%CHECK%print('Expected baseline',p.name,'Stage A',s.name); "
set "CHECK=%CHECK%names=sorted(x.name for x in b.glob('*') if re.fullmatch('[0-9a-f]{64}',x.name) and x.is_dir()); "
set "CHECK=%CHECK%files={str(f):f.relative_to(g.BASE.parent.parent) for d in (p,s) for f in [d/'traces'/(g.CID+ext) for ext in ('.sha256','.json')]}; "
set "CHECK=%CHECK%sys.excepthook=lambda t,e,tb: print(t.__name__,getattr(e,'errno',None),files.get(getattr(e,'filename',None),'Local validation failed'),'Available baselines',names); "
set "CHECK=%CHECK%g.load_trace(p,g.CID); g.load_trace(s,g.CID); print('Both trace hashes verified.'); "
set "CHECK=%CHECK%link=s/'review-source.json'; ref=g.read(link)['fingerprint'] if link.exists() else s.name; assert re.fullmatch('[0-9a-f]{64}',ref); "
set "CHECK=%CHECK%form=g.read(s.parent/ref/'review.json'); print('Nonblank evidence_notes:',bool(str(form.get('evidence_notes') or '').strip()),'reviewed_all_reasons:',form.get('reviewed_all_reasons') is True)"
"%PY%" -B -c "%CHECK%" 2>nul
exit /b

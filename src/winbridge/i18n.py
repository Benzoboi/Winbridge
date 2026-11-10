"""User-facing strings, in one table so translating winbridge means editing one file.

English is the fallback for every key. Hungarian is picked when the locale starts with "hu"
(LC_ALL, then LC_MESSAGES, then LANG; WINBRIDGE_LANG overrides all of them).
Terminal-only CLI output stays English; everything a desktop user sees goes through tr().
"""
from __future__ import annotations

import os

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        # window / main page
        "app.title": "Winbridge",
        "tab.apps": "Apps",
        "tab.setup": "Setup",
        "btn.open_exe": "Open .exe",
        "tip.open_exe": "Run or install a Windows program",
        "apps.empty.title": "No apps yet",
        "apps.empty.desc": "Run or install a Windows program to get started. "
                           "You can also drop a .exe file onto this window.",
        "apps.empty.button": "Run or install a .exe",
        "tip.app_menu": "More options",
        "menu.open_prefix": "Open prefix folder",
        "menu.kill": "Kill app",
        "menu.remove": "Remove",
        "remove.heading": "Remove {name}?",
        "remove.body": "The app and its data (its Windows folder, if no other app uses it) will be deleted.",
        "btn.cancel": "Cancel",
        "btn.remove": "Remove",
        "btn.close": "Close",
        "btn.open_log": "Open log",
        "filechooser.title": "Open Windows program",
        "filechooser.filter": "Windows programs",
        "toast.starting": "Starting {name}…",
        "toast.launch_failed": "Could not start the program",
        "toast.run_failed": "Could not run the program",
        "toast.removed": "Removed {name}",
        "toast.remove_failed": "Remove failed",
        "toast.killed": "Stopped {name}",
        "toast.kill_failed": "Could not stop the app",
        "toast.no_prefix": "{name} has no Windows folder yet",
        "toast.open_failed": "Could not open the folder",
        "toast.installing": "Installing {name}… This can take a few minutes.",
        "toast.installed": "Installed {names}",
        "toast.install_nothing": "The installer finished, but no new programs were found",
        "toast.install_failed": "Install failed",
        "toast.not_windows": "{name} is not a Windows program",
        "toast.queued": "{name} will start when setup is finished",
        "toast.status_failed": "Status check failed",
        "toast.assoc_on": "File association enabled",
        "toast.assoc_off": "File association removed",
        "toast.assoc_failed": "Could not change the file association",
        "toast.all_set": "All set",
        "toast.some_failed": "Some steps failed, see the log",
        "toast.setup_failed": "Setup failed: {error}",
        # setup / health page
        "status.title": "System status",
        "status.desc": "Required and optional components",
        "dep.ok": "OK",
        "dep.missing": "Missing",
        "install.title": "Install",
        "fix.title": "Fix everything",
        "fix.subtitle": "Installs system components, the Windows compatibility layer and the .exe file association",
        "integration.title": "Integration",
        "assoc.title": "Open .exe files with Winbridge",
        "assoc.subtitle": "Double-clicking a Windows program runs it with Winbridge",
        # updates
        "upd.title": "Updates",
        "upd.desc": "Keeps the Windows compatibility layer (umu-launcher, GE-Proton) up to date",
        "upd.check.title": "Check for updates",
        "upd.check.btn": "Check now",
        "upd.last": "Last checked: {when}",
        "upd.never": "Not checked yet",
        "upd.auto.title": "Update automatically",
        "upd.auto.subtitle": "Checks once a week in the background",
        "upd.system.title": "System components",
        "upd.system.subtitle": "Wine, winetricks and Lutris are updated by your system updater",
        "upd.comp.umu": "umu-launcher",
        "upd.comp.proton": "GE-Proton",
        "toast.upd_checking": "Checking for updates…",
        "toast.upd_current": "Everything is up to date",
        "toast.upd_done": "Updated: {names}",
        "toast.upd_failed": "Update failed: {names}",
        "toast.upd_offline": "No network connection",
        "toast.upd_auto_failed": "Could not save the setting",
        # first-run wizard
        "wiz.checking": "Checking your system…",
        "wiz.welcome.title": "Welcome to Winbridge",
        "wiz.welcome.intro": "Winbridge runs Windows programs on this computer. A few things need to be "
                             "set up first. This happens only once and takes a few minutes.",
        "wiz.plan.system": "Install system components (Wine and graphics libraries). "
                           "You will be asked for your password once.",
        "wiz.plan.runtime": "Download the Windows compatibility layer (a few hundred MB).",
        "wiz.plan.mime": "Make .exe files open with Winbridge when you double-click them.",
        "wiz.btn.setup": "Set up",
        "wiz.btn.later": "Not now",
        "wiz.step.system": "Installing system components",
        "wiz.step.runtime": "Downloading Windows compatibility layer",
        "wiz.step.mime": "Registering .exe files",
        "wiz.progress.title": "Setting things up",
        "wiz.progress.desc": "You can keep using your computer while this runs. Please keep this window open.",
        "wiz.step_count": "Step {n} of {total}: {label}",
        "wiz.details": "Details",
        "wiz.done.title": "All set!",
        "wiz.done.desc": "You can now double-click any .exe file to run it, or open one here.",
        "wiz.done.desc_pending": "Starting {name}…",
        "wiz.btn.open_exe": "Open a .exe",
        "wiz.btn.apps": "Show my apps",
        "wiz.failed.title": "Setup did not finish",
        "wiz.failed.desc": "These steps did not succeed: {steps}. Windows programs may still work. "
                           "You can try again or continue anyway.",
        "wiz.btn.retry": "Try again",
        "wiz.btn.continue": "Continue anyway",
        # desktop notifications (cli)
        "notify.first_run.title": "Winbridge: first-time setup",
        "notify.first_run.body": "Installing components. A password prompt may appear.",
        "notify.not_file": "Winbridge: not a file",
        "notify.installing.title": "Installing {name}",
        "notify.installing.body": "This can take a few minutes.",
        "notify.installed.title": "Installed {names}",
        "notify.installed.body": "Find it in your applications menu.",
        "notify.install_nothing.title": "{name} finished",
        "notify.install_nothing.body": "No new programs were found.",
        # .reg import and adopting already-installed programs
        "reg.invalid": "{file} is not a Windows registry file",
        "reg.no_apps": "No installed program to import {file} into",
        "reg.done": "Imported {file} into {name}",
        "reg.failed": "Could not import {file}",
        "reg.failed.body": "regedit exited with code {code}.",
        "reg.choose.heading": "Import {file} into which program?",
        "reg.choose.body": "This changes the Windows registry of the program you choose. "
                           "Only import files from sources you trust.",
        "reg.use_cli": "Several programs are installed. Run: winbridge reg FILE --app ID",
        "btn.import": "Import",
        "toast.adopted": "Added to the menu: {names}",
        "notify.start_failed": "Winbridge could not start the program",
        "notify.log": "Details: {path}",
        # failure diagnosis
        "diag.unknown_dll": "a Windows system file (DLL)",
        "diag.anticheat.title": "{program} uses anti-cheat that does not work on Linux",
        "diag.anticheat.explain": "This game is protected by {engine}. That protection is not supported "
                                  "under Wine/Proton unless the game's makers enabled Linux support.",
        "diag.anticheat.suggest": "Check ProtonDB (protondb.com) for this game. If the game is on Steam, "
                                  "running it through Steam may work.",
        "diag.kernel_driver.title": "{program} needs a Windows driver",
        "diag.kernel_driver.explain": "This program tried to install or load a Windows kernel driver. "
                                      "Windows drivers cannot run on Linux.",
        "diag.kernel_driver.suggest": "Look for a Linux version of the program or a Linux driver for the device.",
        "diag.wine_start.title": "The Windows compatibility layer did not start",
        "diag.wine_start.explain": "Wine/Proton could not start, so {program} never ran.",
        "diag.wine_start.suggest": "Open Winbridge and choose Setup, then Fix everything. "
                                   "Restarting the computer after updates can also help.",
        "diag.arch32.title": "{program} needs 32-bit Windows support",
        "diag.arch32.explain": "This is a 32-bit program, and the 32-bit part of Wine is missing "
                               "or this Windows environment cannot run it.",
        "diag.arch32.suggest": "Open Winbridge and choose Setup, then Fix everything to install "
                               "32-bit support.",
        "diag.dos16.title": "{program} is a very old (DOS or 16-bit) program",
        "diag.dos16.explain": "Programs from the DOS and Windows 3.x era cannot run in a modern "
                              "64-bit Windows environment.",
        "diag.dos16.suggest": "Try DOSBox for DOS programs. Check the program's website for a newer version.",
        "diag.dotnet.title": "{program} needs Microsoft .NET",
        "diag.dotnet.explain": "This program is built on Microsoft .NET. The free replacement that "
                               "comes with Wine does not support everything it needs.",
        "diag.dotnet.suggest": "Check ProtonDB or WineHQ AppDB for this program: it may need the real "
                               ".NET Framework (winetricks dotnet48).",
        "diag.vcruntime.title": "{program} needs the Microsoft Visual C++ runtime",
        "diag.vcruntime.explain": "A required file, {dll}, is missing. It belongs to the Visual C++ "
                                  "runtime that many Windows programs expect.",
        "diag.vcruntime.suggest": "Run the program's own vc_redist installer if it ships one, "
                                  "or add the winetricks verb vcrun2022.",
        "diag.directx.title": "{program} needs extra DirectX files",
        "diag.directx.explain": "A required DirectX file, {dll}, is missing.",
        "diag.directx.suggest": "Run the DirectX setup that comes with the program (often in a "
                                "_CommonRedist or DirectX folder), or add the winetricks verb d3dx9.",
        "diag.missing_dll.title": "{program} is missing a file",
        "diag.missing_dll.explain": "The program needs {dll}, which is not available.",
        "diag.missing_dll.suggest": "Reinstall the program, or check ProtonDB or WineHQ AppDB for "
                                    "which component it needs.",
        "diag.vulkan.title": "Graphics driver problem",
        "diag.vulkan.explain": "{program} could not use your graphics card through Vulkan. "
                               "Windows games need a working Vulkan driver on Linux.",
        "diag.vulkan.suggest": "Install or update your graphics driver, including its 32-bit "
                               "Vulkan part, then restart the computer.",
        "diag.crash.title": "{program} closed right after starting",
        "diag.crash.explain": "The program stopped with an error (code {code}) a few seconds after it started.",
        "diag.crash.suggest": "Try again. If it keeps happening, check ProtonDB or WineHQ AppDB for "
                              "this program; the log has technical details.",
    },
    "hu": {
        "app.title": "Winbridge",
        "tab.apps": "Alkalmazások",
        "tab.setup": "Beállítás",
        "btn.open_exe": ".exe megnyitása",
        "tip.open_exe": "Windows-program futtatása vagy telepítése",
        "apps.empty.title": "Még nincs alkalmazás",
        "apps.empty.desc": "Futtass vagy telepíts egy Windows-programot a kezdéshez. "
                           "Egy .exe fájlt erre az ablakra is húzhatsz.",
        "apps.empty.button": ".exe futtatása vagy telepítése",
        "tip.app_menu": "További lehetőségek",
        "menu.open_prefix": "Prefix mappa megnyitása",
        "menu.kill": "Alkalmazás leállítása",
        "menu.remove": "Eltávolítás",
        "remove.heading": "Eltávolítod: {name}?",
        "remove.body": "Az alkalmazás és az adatai (a Windows-mappája, ha más alkalmazás nem "
                       "használja) törlődnek.",
        "btn.cancel": "Mégse",
        "btn.remove": "Eltávolítás",
        "btn.close": "Bezárás",
        "btn.open_log": "Napló megnyitása",
        "filechooser.title": "Windows-program megnyitása",
        "filechooser.filter": "Windows-programok",
        "toast.starting": "{name} indítása…",
        "toast.launch_failed": "Nem sikerült elindítani a programot",
        "toast.run_failed": "Nem sikerült futtatni a programot",
        "toast.removed": "Eltávolítva: {name}",
        "toast.remove_failed": "Az eltávolítás nem sikerült",
        "toast.killed": "Leállítva: {name}",
        "toast.kill_failed": "Nem sikerült leállítani az alkalmazást",
        "toast.no_prefix": "{name} még nem rendelkezik Windows-mappával",
        "toast.open_failed": "Nem sikerült megnyitni a mappát",
        "toast.installing": "{name} telepítése… Ez eltarthat néhány percig.",
        "toast.installed": "Telepítve: {names}",
        "toast.install_nothing": "A telepítő befejeződött, de nem található új program",
        "toast.install_failed": "A telepítés nem sikerült",
        "toast.not_windows": "{name} nem Windows-program",
        "toast.queued": "{name} a beállítás befejezése után indul",
        "toast.status_failed": "Az állapot ellenőrzése nem sikerült",
        "toast.assoc_on": "Fájltársítás bekapcsolva",
        "toast.assoc_off": "Fájltársítás eltávolítva",
        "toast.assoc_failed": "Nem sikerült módosítani a fájltársítást",
        "toast.all_set": "Minden kész",
        "toast.some_failed": "Néhány lépés nem sikerült, lásd a naplót",
        "toast.setup_failed": "A beállítás nem sikerült: {error}",
        "status.title": "Rendszerállapot",
        "status.desc": "Szükséges és opcionális összetevők",
        "dep.ok": "Rendben",
        "dep.missing": "Hiányzik",
        "install.title": "Telepítés",
        "fix.title": "Minden javítása",
        "fix.subtitle": "Telepíti a rendszerösszetevőket, a Windows-kompatibilitási réteget és az "
                        ".exe fájltársítást",
        "integration.title": "Integráció",
        "assoc.title": ".exe fájlok megnyitása a Winbridge-dzsel",
        "assoc.subtitle": "Dupla kattintásra a Windows-programok a Winbridge-dzsel indulnak",
        # frissítések
        "upd.title": "Frissítések",
        "upd.desc": "Naprakészen tartja a Windows-kompatibilitási réteget (umu-launcher, GE-Proton)",
        "upd.check.title": "Frissítések keresése",
        "upd.check.btn": "Keresés most",
        "upd.last": "Utolsó ellenőrzés: {when}",
        "upd.never": "Még nem volt ellenőrzés",
        "upd.auto.title": "Automatikus frissítés",
        "upd.auto.subtitle": "Hetente egyszer ellenőrzi a háttérben",
        "upd.system.title": "Rendszerösszetevők",
        "upd.system.subtitle": "A Wine, a winetricks és a Lutris frissítését a rendszer frissítője végzi",
        "upd.comp.umu": "umu-launcher",
        "upd.comp.proton": "GE-Proton",
        "toast.upd_checking": "Frissítések keresése…",
        "toast.upd_current": "Minden naprakész",
        "toast.upd_done": "Frissítve: {names}",
        "toast.upd_failed": "A frissítés nem sikerült: {names}",
        "toast.upd_offline": "Nincs hálózati kapcsolat",
        "toast.upd_auto_failed": "A beállítást nem sikerült elmenteni",
        "wiz.checking": "A rendszer ellenőrzése…",
        "wiz.welcome.title": "Üdvözöl a Winbridge",
        "wiz.welcome.intro": "A Winbridge Windows-programokat futtat ezen a számítógépen. Előbb néhány "
                             "dolgot be kell állítani. Ez csak egyszer történik meg, és néhány percig tart.",
        "wiz.plan.system": "Rendszerösszetevők telepítése (Wine és grafikus könyvtárak). "
                           "Egyszer kérni fogja a jelszavadat.",
        "wiz.plan.runtime": "A Windows-kompatibilitási réteg letöltése (néhány száz MB).",
        "wiz.plan.mime": "Az .exe fájlok dupla kattintásra a Winbridge-dzsel nyíljanak meg.",
        "wiz.btn.setup": "Beállítás",
        "wiz.btn.later": "Most nem",
        "wiz.step.system": "Rendszerösszetevők telepítése",
        "wiz.step.runtime": "A Windows-kompatibilitási réteg letöltése",
        "wiz.step.mime": "Az .exe fájlok társítása",
        "wiz.progress.title": "Beállítás folyamatban",
        "wiz.progress.desc": "Közben nyugodtan használhatod a gépet. Kérjük, ne zárd be ezt az ablakot.",
        "wiz.step_count": "{n}/{total}. lépés: {label}",
        "wiz.details": "Részletek",
        "wiz.done.title": "Minden kész!",
        "wiz.done.desc": "Mostantól bármelyik .exe fájlt elindíthatod dupla kattintással, vagy itt is "
                         "megnyithatod.",
        "wiz.done.desc_pending": "{name} indítása…",
        "wiz.btn.open_exe": ".exe megnyitása",
        "wiz.btn.apps": "Alkalmazásaim",
        "wiz.failed.title": "A beállítás nem fejeződött be",
        "wiz.failed.desc": "Ezek a lépések nem sikerültek: {steps}. A Windows-programok ettől még "
                           "működhetnek. Próbáld újra, vagy folytasd így.",
        "wiz.btn.retry": "Újrapróbálás",
        "wiz.btn.continue": "Folytatás így",
        "notify.first_run.title": "Winbridge: első beállítás",
        "notify.first_run.body": "Összetevők telepítése. Megjelenhet egy jelszókérő ablak.",
        "notify.not_file": "Winbridge: ez nem fájl",
        "notify.installing.title": "{name} telepítése",
        "notify.installing.body": "Ez eltarthat néhány percig.",
        "notify.installed.title": "Telepítve: {names}",
        "notify.installed.body": "Az alkalmazásmenüben találod.",
        "notify.install_nothing.title": "{name} befejeződött",
        "notify.install_nothing.body": "Nem található új program.",
        "reg.invalid": "A(z) {file} nem Windows-regisztrációs fájl",
        "reg.no_apps": "Nincs telepített program, amelybe a(z) {file} importálható",
        "reg.done": "A(z) {file} importálva ide: {name}",
        "reg.failed": "A(z) {file} importálása nem sikerült",
        "reg.failed.body": "A regedit {code} hibakóddal lépett ki.",
        "reg.choose.heading": "Melyik programba importáljuk: {file}?",
        "reg.choose.body": "Ez módosítja a kiválasztott program Windows-regisztrációs adatbázisát. "
                           "Csak megbízható forrásból származó fájlt importálj.",
        "reg.use_cli": "Több program is telepítve van. Futtasd: winbridge reg FÁJL --app AZONOSÍTÓ",
        "btn.import": "Importálás",
        "toast.adopted": "Felkerült a menübe: {names}",
        "notify.start_failed": "A Winbridge nem tudta elindítani a programot",
        "notify.log": "Részletek: {path}",
        "diag.unknown_dll": "egy Windows-rendszerfájl (DLL)",
        "diag.anticheat.title": "A(z) {program} Linuxon nem működő csalásvédelmet használ",
        "diag.anticheat.explain": "Ezt a játékot a(z) {engine} védi. Ez a védelem Wine/Proton alatt nem "
                                  "működik, hacsak a játék készítői nem engedélyezték a Linux-támogatást.",
        "diag.anticheat.suggest": "Nézd meg a játékot a ProtonDB-n (protondb.com). Ha a játék Steamen "
                                  "van, a Steamen keresztül működhet.",
        "diag.kernel_driver.title": "A(z) {program} Windows-illesztőprogramot igényel",
        "diag.kernel_driver.explain": "A program Windows-kernelillesztőt próbált telepíteni vagy betölteni. "
                                      "Windows-illesztők Linuxon nem futnak.",
        "diag.kernel_driver.suggest": "Keress a programból Linuxos változatot, vagy Linuxos "
                                      "illesztőprogramot az eszközhöz.",
        "diag.wine_start.title": "A Windows-kompatibilitási réteg nem indult el",
        "diag.wine_start.explain": "A Wine/Proton nem tudott elindulni, ezért a(z) {program} el sem indult.",
        "diag.wine_start.suggest": "Nyisd meg a Winbridge-et, válaszd a Beállítás lapot, majd a "
                                   "Minden javítása gombot. Frissítések után az újraindítás is segíthet.",
        "diag.arch32.title": "A(z) {program} 32 bites Windows-támogatást igényel",
        "diag.arch32.explain": "Ez egy 32 bites program, és a Wine 32 bites része hiányzik, vagy ez a "
                               "Windows-környezet nem tudja futtatni.",
        "diag.arch32.suggest": "Nyisd meg a Winbridge-et, válaszd a Beállítás lapot, majd a Minden "
                               "javítása gombot a 32 bites támogatás telepítéséhez.",
        "diag.dos16.title": "A(z) {program} nagyon régi (DOS-os vagy 16 bites) program",
        "diag.dos16.explain": "A DOS és a Windows 3.x korabeli programok nem futnak modern, 64 bites "
                              "Windows-környezetben.",
        "diag.dos16.suggest": "DOS-programokhoz próbáld a DOSBoxot. Nézd meg, van-e újabb változat a "
                              "program weboldalán.",
        "diag.dotnet.title": "A(z) {program} Microsoft .NET-et igényel",
        "diag.dotnet.explain": "Ez a program Microsoft .NET-re épül. A Wine-nal érkező szabad "
                               "helyettesítő nem támogat mindent, amire szüksége van.",
        "diag.dotnet.suggest": "Nézd meg a programot a ProtonDB-n vagy a WineHQ AppDB-n: lehet, hogy a "
                               "valódi .NET Framework kell hozzá (winetricks dotnet48).",
        "diag.vcruntime.title": "A(z) {program} a Microsoft Visual C++ futtatókörnyezetet igényli",
        "diag.vcruntime.explain": "Hiányzik egy szükséges fájl: {dll}. Ez a Visual C++ "
                                  "futtatókörnyezet része, amelyre sok Windows-program számít.",
        "diag.vcruntime.suggest": "Futtasd a programhoz mellékelt vc_redist telepítőt, ha van, vagy add "
                                  "hozzá a vcrun2022 winetricks-csomagot.",
        "diag.directx.title": "A(z) {program} további DirectX-fájlokat igényel",
        "diag.directx.explain": "Hiányzik egy szükséges DirectX-fájl: {dll}.",
        "diag.directx.suggest": "Futtasd a programhoz mellékelt DirectX-telepítőt (gyakran a "
                                "_CommonRedist vagy DirectX mappában), vagy add hozzá a d3dx9 "
                                "winetricks-csomagot.",
        "diag.missing_dll.title": "A(z) {program} egyik fájlja hiányzik",
        "diag.missing_dll.explain": "A programnak szüksége van erre: {dll}, de nem érhető el.",
        "diag.missing_dll.suggest": "Telepítsd újra a programot, vagy nézd meg a ProtonDB-n vagy a "
                                    "WineHQ AppDB-n, milyen összetevő kell hozzá.",
        "diag.vulkan.title": "Grafikus illesztőprogram-hiba",
        "diag.vulkan.explain": "A(z) {program} nem tudta használni a videokártyát Vulkanon keresztül. "
                               "A Windows-játékokhoz Linuxon működő Vulkan-illesztő kell.",
        "diag.vulkan.suggest": "Telepítsd vagy frissítsd a grafikus illesztőprogramot, a 32 bites "
                               "Vulkan-részével együtt, majd indítsd újra a gépet.",
        "diag.crash.title": "A(z) {program} rögtön az indulás után bezárult",
        "diag.crash.explain": "A program hibával állt le (hibakód: {code}) néhány másodperccel az indulás után.",
        "diag.crash.suggest": "Próbáld újra. Ha ismét előfordul, nézd meg a programot a ProtonDB-n vagy "
                              "a WineHQ AppDB-n; a napló technikai részleteket tartalmaz.",
    },
}

_LOCALE_VARS = ("WINBRIDGE_LANG", "LC_ALL", "LC_MESSAGES", "LANG")


def language() -> str:
    """'hu' or 'en', from the first non-empty locale variable (POSIX precedence)."""
    for var in _LOCALE_VARS:
        val = os.environ.get(var, "")
        if val:
            return "hu" if val.lower().startswith("hu") else "en"
    return "en"


def tr(key: str, **fmt: object) -> str:
    """Translated string for key; unknown keys fall back to English, then to the key itself."""
    text = STRINGS.get(language(), {}).get(key) or STRINGS["en"].get(key, key)
    if not fmt:
        return text
    try:
        return text.format(**fmt)
    except (KeyError, IndexError, ValueError):
        return text

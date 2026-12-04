<#
.SYNOPSIS
  Assistant, Windows : dossiers, ACL reservee a l'utilisateur courant, taches planifiees DESACTIVEES.

.DESCRIPTION
  1. Verifie Python 3.12 (lanceur py) et le fuseau regle : sans [general] fuseau, l'heure de Windows est suivie ; avec un
     nom IANA, installe au besoin le paquet tzdata (pip --user) : Windows n'a pas de base de fuseaux que Python sache lire.
  2. Cree les dossiers de configuration (%APPDATA%\assistant, %APPDATA%\m365) et d'etat (%LOCALAPPDATA%\assistant,
     %LOCALAPPDATA%\m365) et y pose une ACL reservee a l'utilisateur courant : heritage retire, controle total pour lui
     seul, herite par tout ce qui sera cree dedans (chmod ne protege rien sous Windows). `assistant etat` dit si elle manque.
  3. Cree, DESACTIVEES, les taches du dossier \Assistant\ du Planificateur, comme les unites systemd de Linux :
       collecte    toutes les 5 min   assistant collecter
       teams       chaque minute      assistant collecter --teams
       sauvegarde  chaque jour 12:30  assistant sauvegarder (rattrapee si le poste etait eteint)
     La fenetre horaire (jours ouvres, 8h-20h, heure locale) est decidee par le code. Les taches tournent avec pythonw (aucune
     fenetre), seulement quand l'utilisateur a ouvert sa session.
  N'ACTIVE RIEN : l'activation est la bascule, decidee avec le titulaire. Apres quoi :
       Enable-ScheduledTask -TaskPath '\Assistant\' -TaskName collecte   (puis teams, sauvegarde)
  Rejouable : les dossiers existants gardent leur contenu, les taches sont recreees (desactivees).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File plateforme\windows\installer.ps1
#>
[CmdletBinding()]
param(
    # chemin de python.exe (3.12 ou plus) ; par defaut : celui que donne `py -3.12`
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$racine = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

# ------------------------------------------------------------------ 1. Python et fuseau
# Windows PowerShell 5.1 : la sortie d'erreur d'un executable redirigee sous ErrorActionPreference=Stop devient une
# erreur bloquante ; les appels natifs passent donc par Natif (Continue le temps de l'appel), le code de sortie decide.
function Natif {
    param([string]$Exe, [string[]]$Arguments)
    $ancien = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { $sortie = & $Exe @Arguments 2>$null } finally { $ErrorActionPreference = $ancien }
    return @{ Code = $LASTEXITCODE; Sortie = @($sortie) }
}
if (-not $Python) {
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
        throw "Lanceur py introuvable : installer Python 3.12 depuis python.org, avec le lanceur py."
    }
    $r = Natif "py" @("-3.12", "-c", "import sys; print(sys.executable)")
    if ($r.Code -ne 0 -or -not $r.Sortie[0]) {
        throw "Python 3.12 introuvable (py -3.12) : l'installer depuis python.org, avec le lanceur py."
    }
    $Python = [string]$r.Sortie[0]
}
$Python = $Python.Trim()
& $Python -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"
if ($LASTEXITCODE -ne 0) { throw "$Python n'est pas en version 3.12 ou plus." }
$Pythonw = Join-Path (Split-Path -Parent $Python) "pythonw.exe"
if (-not (Test-Path $Pythonw)) { throw "pythonw.exe introuvable a cote de $Python." }

# aucun fuseau impose. Sans [general] fuseau dans assistant.ini, l'application suit l'heure de Windows (rien a
# installer) ; avec un nom IANA, Python a besoin du paquet tzdata.
$testFuseau = "import sys; sys.path.insert(0, sys.argv[1]); from assistant import config; config.charger()"
if ((Natif $Python @("-X", "utf8", "-c", $testFuseau, $racine)).Code -ne 0) {
    Write-Host "Fuseau de [general] fuseau illisible par Python : installation du paquet tzdata (pip --user)."
    & $Python -m pip install --user --disable-pip-version-check --quiet tzdata
    if ((Natif $Python @("-X", "utf8", "-c", $testFuseau, $racine)).Code -ne 0) {
        throw "Configuration illisible : verifier [general] fuseau (nom IANA) dans %APPDATA%\assistant\assistant.ini."
    }
}

# ------------------------------------------------------------------ 2. Dossiers et ACL
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$dossiers = @(
    (Join-Path $env:APPDATA "assistant"),
    (Join-Path $env:APPDATA "m365"),
    (Join-Path $env:LOCALAPPDATA "assistant"),
    (Join-Path $env:LOCALAPPDATA "m365")
)
foreach ($d in $dossiers) {
    New-Item -ItemType Directory -Force -Path $d -ErrorAction Stop | Out-Null
    # heritage retire (/inheritance:r), seul l'utilisateur courant (par son SID), controle total, herite par les
    # sous-dossiers (CI) et les fichiers (OI) ; /T : aussi ce qui existe deja dedans
    & icacls $d /inheritance:r /grant:r "*${sid}:(OI)(CI)F" /T /C /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls a echoue sur $d (code $LASTEXITCODE)." }
    Write-Host "dossier protege : $d"
}

# ------------------------------------------------------------------ 3. Taches planifiees (desactivees)
$chemin = "\Assistant\"
$compte = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name     # DOMAINE\nom, AzureAD\nom compris
$principal = New-ScheduledTaskPrincipal -UserId $compte -LogonType Interactive -RunLevel Limited
$minuit = (Get-Date).Date
$taches = @(
    @{ Nom = "collecte"; Args = "collecter"; Limite = 8;
       Declencheur = (New-ScheduledTaskTrigger -Once -At $minuit -RepetitionInterval (New-TimeSpan -Minutes 5));
       Rattraper = $false; Description = "assistant : collecte M365 (mails, agenda) toutes les 5 min" },
    @{ Nom = "teams"; Args = "collecter --teams"; Limite = 3;
       Declencheur = (New-ScheduledTaskTrigger -Once -At $minuit -RepetitionInterval (New-TimeSpan -Minutes 1));
       Rattraper = $false; Description = "assistant : collecte Teams chaque minute" },
    @{ Nom = "sauvegarde"; Args = "sauvegarder"; Limite = 30;
       Declencheur = (New-ScheduledTaskTrigger -Daily -At "12:30");
       Rattraper = $true; Description = "assistant : sauvegarde de la base, chaque jour" }
)
foreach ($t in $taches) {
    $action = New-ScheduledTaskAction -Execute $Pythonw -Argument ("-X utf8 -m assistant " + $t.Args) -WorkingDirectory $racine
    $rattraper = [bool]$t.Rattraper
    $reglages = New-ScheduledTaskSettingsSet -Disable -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Minutes $t.Limite) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable:$rattraper -Priority 7
    Register-ScheduledTask -TaskPath $chemin -TaskName $t.Nom -Action $action -Trigger $t.Declencheur `
        -Settings $reglages -Principal $principal -Description $t.Description -Force | Out-Null
    $etat = (Get-ScheduledTask -TaskPath $chemin -TaskName $t.Nom).State
    Write-Host ("tache {0}{1} : {2}" -f $chemin, $t.Nom, $etat)
}

Write-Host ""
Write-Host "python : $Python"
Write-Host "depot  : $racine"
Write-Host "Taches creees et DESACTIVEES ; rien n'est active. Activer : Enable-ScheduledTask -TaskPath '\Assistant\' -TaskName collecte"

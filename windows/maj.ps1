# Mise à jour du programme depuis le dépôt privé GitHub.
# Ne remplace que les fichiers qui ont changé. Ne supprime jamais les cours,
# le journal, les modèles ni les outils déjà installés.
$ErrorActionPreference = "Stop"
$racine  = Split-Path -Parent $MyInvocation.MyCommand.Path
$outils  = Join-Path $racine "outils"
$fJeton  = Join-Path $outils "jeton.txt"
$depot   = "ioklgjgjhy/acces-cours"
$branche = "main"
$sous    = "windows"          # le dossier du programme dans le dépôt

if (-not (Test-Path $outils)) { New-Item -ItemType Directory -Path $outils | Out-Null }

Write-Host ""
Write-Host "  Mise a jour du programme"
Write-Host "  ========================"
Write-Host ""

# --- le jeton, demandé une seule fois ---
if (Test-Path $fJeton) {
  $jeton = (Get-Content $fJeton -Raw).Trim()
} else {
  Write-Host "  Le depot est prive : colle ton jeton GitHub."
  Write-Host "  Il sera garde sur ce disque pour les prochaines fois."
  Write-Host ""
  $sec = Read-Host "  Jeton" -AsSecureString
  $jeton = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
  if (-not $jeton) { Write-Host "  Aucun jeton. Rien n'a ete fait."; Read-Host; exit 1 }
  Set-Content -Path $fJeton -Value $jeton -NoNewline
}

$entetes = @{ Authorization = "Bearer $jeton"; Accept = "application/vnd.github+json";
              "User-Agent" = "acces-cours" }

# --- la liste des fichiers du dépôt ---
Write-Host "  Lecture du depot..."
try {
  $arbre = Invoke-RestMethod -Headers $entetes -Uri `
    "https://api.github.com/repos/$depot/git/trees/$branche`?recursive=1"
} catch {
  Write-Host ""
  Write-Host "  Impossible de joindre le depot."
  Write-Host "  Si le jeton a expire, supprime outils\jeton.txt et relance."
  Write-Host "  Detail : $($_.Exception.Message)"
  Write-Host ""
  Read-Host "  Entree pour fermer"
  exit 1
}

$fichiers = $arbre.tree | Where-Object { $_.type -eq "blob" -and $_.path.StartsWith("$sous/") }
if (-not $fichiers) {
  Write-Host "  Le depot ne contient pas encore de version Windows."
  Read-Host "  Entree pour fermer"
  exit 1
}

# --- empreinte Git d'un fichier local, pour ne rien retelecharger pour rien ---
function Empreinte-Git($chemin) {
  if (-not (Test-Path $chemin)) { return "" }
  $o = [IO.File]::ReadAllBytes($chemin)
  $t = [Text.Encoding]::ASCII.GetBytes("blob $($o.Length)`0")
  $tout = New-Object byte[] ($t.Length + $o.Length)
  [Array]::Copy($t, 0, $tout, 0, $t.Length)
  [Array]::Copy($o, 0, $tout, $t.Length, $o.Length)
  $sha = [Security.Cryptography.SHA1]::Create()
  -join ($sha.ComputeHash($tout) | ForEach-Object { $_.ToString("x2") })
}

$neufs = 0; $inchanges = 0; $erreurs = 0
foreach ($f in $fichiers) {
  $rel = $f.path.Substring($sous.Length + 1)
  $local = Join-Path $racine $rel
  if ((Empreinte-Git $local) -eq $f.sha) { $inchanges++; continue }

  $dossier = Split-Path -Parent $local
  if ($dossier -and -not (Test-Path $dossier)) {
    New-Item -ItemType Directory -Path $dossier -Force | Out-Null
  }
  try {
    $b = Invoke-RestMethod -Headers $entetes -Uri "https://api.github.com/repos/$depot/git/blobs/$($f.sha)"
    [IO.File]::WriteAllBytes($local, [Convert]::FromBase64String($b.content))
    Write-Host ("  mis a jour : {0}" -f $rel)
    $neufs++
  } catch {
    Write-Host ("  ECHEC : {0} -- {1}" -f $rel, $_.Exception.Message)
    $erreurs++
  }
}

Write-Host ""
if ($neufs -eq 0 -and $erreurs -eq 0) {
  Write-Host "  Tout est deja a jour ($inchanges fichier(s))."
} else {
  Write-Host "  $neufs fichier(s) mis a jour, $inchanges inchange(s), $erreurs echec(s)."
}
Write-Host ""
Write-Host "  Tes cours, le journal et les outils installes n'ont pas ete touches."
Write-Host ""
Read-Host "  Entree pour fermer"

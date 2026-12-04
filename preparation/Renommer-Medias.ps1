#requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Dossier)
# Keep the dedicated console open when the uploader starts PowerShell with -File.
$launchArguments = [Environment]::GetCommandLineArgs()
$directConsole = $false
for ($index = 1; $index -lt $launchArguments.Length - 1; $index++) {
    if ($launchArguments[$index] -in @('-File', '-f')) {
        $directConsole = $launchArguments[$index + 1] -eq $PSCommandPath
        break
    }
}
try {
$ErrorActionPreference = 'Stop'
$tmdbHeaders = $null
$tmdbKey = [Environment]::GetEnvironmentVariable('VELDRA_RENAME_TMDB_KEY', 'Process')
$ffprobe = Join-Path $PSScriptRoot 'ffprobe.exe'
if (-not (Test-Path -LiteralPath $ffprobe)) {
    $found = Get-Command ffprobe.exe -ErrorAction SilentlyContinue
    if ($found) { $ffprobe = $found.Source } else { $ffprobe = $null }
}
$root = Get-Item -LiteralPath $Dossier
if (-not $root.PSIsContainer) { throw 'Le chemin selectionne doit etre un dossier.' }
$extensions = @('.mkv','.mp4','.avi','.m4v','.mov','.ts','.webm','.m2ts')

function Get-MatchValue([string]$s,[string]$pattern) {
    $m = [regex]::Match($s,$pattern,'IgnoreCase')
    if ($m.Success) { return $m.Groups[1].Value }
    return $null
}
function Normalize-Title([string]$s) {
    $s = $s.Normalize([Text.NormalizationForm]::FormD) -replace '\p{Mn}', ''
    $s = $s -replace '[._]+',' ' -replace '[^\p{L}\p{N} ]',' '
    return (($s -replace '\s+',' ').Trim()).ToLowerInvariant()
}
function Get-Tmdb([string]$query,[string]$type,[string]$year) {
    if (-not $script:tmdbKey -and -not $script:tmdbHeaders) {
        $token = [Environment]::GetEnvironmentVariable('TMDB_TOKEN','User')
        if ([string]::IsNullOrWhiteSpace($token)) { throw 'Renseigne ta cle TMDB dans les reglages de Veldra Local.' }
        $script:tmdbHeaders = @{ Authorization = "Bearer $($token.Trim())"; Accept = 'application/json' }
    }
    $uri = "https://api.themoviedb.org/3/search/$type" + '?query=' + [uri]::EscapeDataString($query) + '&language=fr-FR&include_adult=false'
    if ($type -eq 'movie' -and $year) { $uri += '&year=' + $year }
    if ($script:tmdbKey) { $uri += '&api_key=' + $script:tmdbKey }
    try { return Invoke-RestMethod -Uri $uri -Headers $script:tmdbHeaders -TimeoutSec 15 }
    catch { Write-Warning "TMDB indisponible pour '$query'. Verifie la cle et la connexion."; return $null }
}
function Get-Technical($file) {
    if (-not $ffprobe) { return $null }
    try {
        $raw = & $ffprobe -v error -show_streams -of json $file.FullName 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $raw) { return $null }
        $streams = (($raw -join "`n") | ConvertFrom-Json).streams
        $video = $streams | Where-Object { $_.codec_type -eq 'video' -and $_.disposition.attached_pic -ne 1 } | Select-Object -First 1
        if (-not $video) { return $null }
        $height = [int]$video.height
        $width = [int]$video.width
        $resolution = if ($height -ge 2000 -or $width -ge 3840) {'2160p'} elseif ($height -ge 1000 -or $width -ge 1920) {'1080p'} elseif ($height -ge 700 -or $width -ge 1280) {'720p'} elseif ($height -ge 560) {'576p'} elseif ($height -ge 450) {'480p'} else {$null}
        $codec = switch ($video.codec_name) { 'h264' {'H264'} 'hevc' {'H265'} 'av1' {'AV1'} default {$null} }
        $audios = @($streams | Where-Object { $_.codec_type -eq 'audio' })
        $langs = @($audios | ForEach-Object { if ($_.tags -and $_.tags.language) { $_.tags.language.ToLowerInvariant() } })
        $langs = @($langs | Where-Object { $_ -notin @('und','unknown','') } | Select-Object -Unique)
        $lang = if ($langs.Count -gt 1) {'MULTi'} elseif ($langs.Count -eq 1 -and $audios.Count -eq 1 -and $langs[0] -in @('fra','fre','fr')) {'FRENCH'} else {$null}
        $audioTags = @(foreach ($audio in $audios) {
            $format = switch ($audio.codec_name) {
                'ac3' { 'DD' }
                'eac3' { 'DDP' }
                'dts' { if ($audio.profile -eq 'DTS') { 'DTS' } }
                'aac' { 'AAC' }
                'flac' { 'FLAC' }
                'truehd' { 'TrueHD' }
            }
            $layout = switch -Regex ($audio.channel_layout) {
                '^mono$' { '1.0' }
                '^stereo$' { '2.0' }
                '^5\.1(?:\(side\))?$' { '5.1' }
                '^7\.1$' { '7.1' }
            }
            if ($format -and $layout) { "$format$layout" }
        })
        return [pscustomobject]@{Resolution=$resolution;Codec=$codec;Language=$lang;AudioTags=$audioTags;AudioTrackCount=$audios.Count}
    } catch { return $null }
}
function Make-SafeTitle([string]$name) {
    $name = $name -replace '[:\\/\*?"<>|]',' ' -replace '[\s._]+','.'
    return $name.Trim('.')
}

Write-Host "RENOMMAGE V7.2 - profils Actuel et G3MINI"
Write-Host "Dossier : $($root.FullName)"
$validSources = @{ WEB='WEB'; WEBDL='WEB-DL'; WEBRIP='WEBRip'; BLURAY='BluRay'; HDTV='HDTV'; DVDRIP='DVDRip'; BDRIP='BDRip' }
$defaultsInitialized = $false
$defaultGroup = 'Sect0r'
$defaultSource = 'WEB-DL'
$profile = 'Actuel'
$batchLanguageChoice = $null
if (-not $ffprobe) { Write-Warning 'ffprobe.exe non trouve : aucune caracteristique technique manquante ne sera inventee.' }
$files = @(Get-ChildItem -LiteralPath $root.FullName -File | Where-Object { $_.Extension.ToLowerInvariant() -in $extensions })
if (-not $files.Count) { Write-Host 'Aucune video trouvee (ce script examine uniquement les fichiers du dossier choisi).'; return }
$plan = @()
$batch = $files.Count -gt 1 -and (Read-Host 'L = lot homogene / Entree = fichier par fichier').Trim() -ieq 'L'
$seriesResults = @{}
foreach ($file in $files) {
    Write-Host "`n============================================================" -ForegroundColor Cyan
    Write-Host "FICHIER : $($file.Name)" -ForegroundColor Cyan
    $fileAction = if (!$batch) { (Read-Host 'I = Ignorer / Entree = Continuer').Trim() } else { '' }
    if ($fileAction -ieq 'I') { Write-Host 'Fichier ignore : aucune modification.' -ForegroundColor Yellow; continue }
    if ($fileAction) { Write-Warning 'Choix non reconnu : passage au fichier suivant.'; continue }
    if (-not $defaultsInitialized) {
        do {
            $profileChoice = (Read-Host 'Format de nommage [Entree = Actuel / G = G3MINI]').Trim()
        } until (-not $profileChoice -or $profileChoice -ieq 'G')
        if ($profileChoice -ieq 'G') {
            $profile = 'G3MINI'
            $defaultSource = 'WEB'
        }
        Write-Host "`nParametres pour les fichiers a renommer (demandes une seule fois)" -ForegroundColor Cyan
        Write-Host 'Le groupe choisi manuellement ne prouve pas une release officielle.'
        $groupInput = (Read-Host 'Groupe par defaut [Sect0r] (Entree = garder)').Trim()
        if ($groupInput) { $defaultGroup = $groupInput }
        if ($defaultGroup -and $defaultGroup -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_-]*$') {
            throw 'Groupe par defaut invalide : lettres, chiffres, tiret et underscore uniquement.'
        }
        $sourceInput = (Read-Host "Source par defaut [$defaultSource] (Entree = garder ; - = aucune)").Trim()
        if ($sourceInput -eq '-') { $defaultSource = $null }
        elseif ($sourceInput) {
            $sourceKey = ($sourceInput -replace '[ ._-]','').ToUpperInvariant()
            if (-not $validSources.ContainsKey($sourceKey)) { throw 'Source par defaut invalide.' }
            $defaultSource = $validSources[$sourceKey]
        }
        $defaultsInitialized = $true
    }
    $base = $file.BaseName
    $epMatch = [regex]::Match($base,'(?<![A-Za-z0-9])(?:S)?(\d{1,2})(?:[ ._-]*E|x)(\d{1,3})(?!\d)','IgnoreCase')
    $isSeries = $epMatch.Success
    $year = if (-not $isSeries) { Get-MatchValue $base '(?<!\d)((?:19|20)\d{2})(?!\d)' } else { $null }
    if ($isSeries) {
        $candidate = $base.Substring(0,$epMatch.Index)
        $candidate = $candidate -replace '(?i)\s*\[(?:tvdb|tmdb|imdb)id[-=:][^\]]+\]', ''
        $candidate = $candidate -replace '[ ._-]+\(?(?:19|20)\d{2}\)?[ ._-]*$', ''
        $number = 'S{0:00}E{1:00}' -f [int]$epMatch.Groups[1].Value,[int]$epMatch.Groups[2].Value
    } elseif ($year) {
        $ym = [regex]::Match($base,"(?<!\d)$year(?!\d)")
        $candidate = $base.Substring(0,$ym.Index)
        $number = $year
    } else {
        # V4: a film without a year still gets searched by title in TMDB.
        $candidate = $base
        $number = $null
    }
    # Strip technical tags at the end of an otherwise year-less film name.
    # Do not assume source, platform or group when they cannot be verified.
    if (-not $isSeries -and -not $year) {
        $candidate = $candidate -replace '(?i)[ ._-]+(?:TRUEFRENCH|FRENCH|MULTi|VOSTFR|VFQ|VO|480p|576p|720p|1080p|2160p|BluRay|BDRip|WEB[ ._-]?DL|WEB[ ._-]?Rip|HDTV|DVDRip|x264|x265|H[ ._-]?264|H[ ._-]?265|AV1)(?:[ ._-].*)?$', ''
        $candidate = $candidate -replace '(?i)[ ._-]+(?:NF|AMZN|DSNP|HMAX|ATVP)[ ._-].*$', ''
    }
    $candidate = ($candidate -replace '[._]+',' ' -replace '\s+',' ').Trim(' ','-','.')
    if (-not $candidate) { Write-Warning "Titre absent du nom : $($file.Name)"; continue }
    $type = if ($isSeries) {'tv'} else {'movie'}
    if ($batch -and $isSeries -and $seriesResults.ContainsKey($candidate)) {
        $result = $seriesResults[$candidate]
    } else {
        $result = Get-Tmdb $candidate $type $year
        if ($batch -and $isSeries -and $result -and $result.results) { $seriesResults[$candidate] = $result }
    }
    if (-not $result -or -not $result.results) { Write-Warning "Aucun resultat TMDB pour : $($file.Name)"; continue }
    $wanted = Normalize-Title $candidate
    $matches = @($result.results | Where-Object {
        $name = if ($isSeries) {$_.name} else {$_.title}
        $original = if ($isSeries) {$_.original_name} else {$_.original_title}
        (Normalize-Title $name) -eq $wanted -or (Normalize-Title $original) -eq $wanted
    })
    if ($matches.Count -ne 1) { Write-Warning "Titre TMDB ambigu ou non exact pour : $($file.Name)"; continue }
    $item = $matches[0]
    $date = if ($isSeries) {$item.first_air_date} else {$item.release_date}
    if ($year -and $date -and -not $date.StartsWith($year)) { Write-Warning "Annee non confirmee pour : $($file.Name)"; continue }
    if (-not $isSeries -and -not $year) {
        # TMDB must supply a release year; never fabricate it.
        if (-not $date -or $date -notmatch '^((?:19|20)\d{2})-\d{2}-\d{2}$') {
            Write-Warning "Annee de sortie TMDB absente pour : $($file.Name)"; continue
        }
        $number = $Matches[1]
    }
    $seriesYear = $null
    if ($profile -eq 'G3MINI' -and $isSeries) {
        $seriesYear = Get-MatchValue $date '^((?:19|20)\d{2})-\d{2}-\d{2}$'
        if (-not $seriesYear) { Write-Warning "Annee de debut de la serie manquante : $($file.Name)"; continue }
    }
    $title = if ($isSeries) {$item.name} else {$item.title}
    $title = Make-SafeTitle $title
    if (-not $title) { continue }
    $tech = Get-Technical $file
    $language = Get-MatchValue $base '(?<![A-Za-z])((?:TRUEFRENCH|FRENCH|MULTi|VOSTFR|VFQ|VO))(?![A-Za-z])'
    if (-not $language -and $tech) { $language = $tech.Language }
    if ($language -ieq 'MULTI') { $language = 'MULTi' }
    if ($profile -eq 'G3MINI') {
        $variant = 'VFF|VFQ|VFB|VF2|VOF|VOQ|VOB'
        $qualifiedLanguage = "(?:(?:MULTi|FRENCH)\.)?(?:$variant)"
        $explicitLanguage = Get-MatchValue $base "(?<![A-Za-z0-9])($qualifiedLanguage|VOSTFR|VO)(?![A-Za-z0-9])"
        $languageLabel = if ($explicitLanguage) { $explicitLanguage } elseif ($language) { "$language, a preciser" } else { 'non detectee' }
        if ($batch -and $explicitLanguage) {
            $languageEntry = $explicitLanguage
        } else {
            do {
                $languageEntry = (Read-Host "Langue G3MINI [$languageLabel] (ex. VOF, VFF, MULTi.VFF ; - = ignorer)").Trim()
                if (-not $languageEntry) { $languageEntry = $explicitLanguage }
                $validLanguage = $languageEntry -eq '-' -or $languageEntry -match "^(?:$qualifiedLanguage|VOSTFR|VO)$"
                if (!$validLanguage) { Write-Warning 'G3MINI demande la variante : saisissez par exemple MULTi.VFF si elle correspond au fichier.' }
            } until ($validLanguage)
        }
        if ($languageEntry -eq '-') { continue }
        $language = ($languageEntry.ToUpperInvariant() -replace '^MULTI\.', 'MULTi.')
    } else {
        $variant = 'VFF|VFQ|VFB|VF2|VOF|VOQ|VOB'
        $tags = "(?:(?:MULTi|FRENCH)\.(?:$variant)|TRUEFRENCH|FRENCH|MULTi|VOSTFR|VO|$variant)"
        $explicitLanguage = Get-MatchValue $base "(?<![A-Za-z0-9])($tags)(?![A-Za-z0-9])"
        if ($explicitLanguage) { $language = $explicitLanguage }
        $languageLabel = if ($language) { $language } else { 'non detectee' }
        if (!$batch -or $null -eq $batchLanguageChoice) {
            do {
                $languageEntry = (Read-Host "Langue [$languageLabel] (Entree = auto, ex. MULTi.VFF, VFF, VOSTFR ; - = sans langue)").Trim()
                $validLanguage = !$languageEntry -or $languageEntry -eq '-' -or $languageEntry -match "^$tags$"
                if (!$validLanguage) { Write-Warning 'Tag de langue invalide. Exemple : MULTi.VFF.' }
            } until ($validLanguage)
            if ($batch) { $batchLanguageChoice = $languageEntry }
        } else {
            $languageEntry = $batchLanguageChoice
        }
        if ($languageEntry -eq '-') { $language = $null }
        elseif ($languageEntry) { $language = $languageEntry }
        if ($language) { $language = $language.ToUpperInvariant() -replace '^MULTI(?=\.|$)', 'MULTi' }
    }
    $resolution = Get-MatchValue $base '(?<!\d)(480p|576p|720p|1080p|2160p)(?!\d)'
    if ($tech -and $tech.Resolution) { $resolution = $tech.Resolution }
    $source = Get-MatchValue $base '(?<![A-Za-z0-9])(Blu[ ._-]?Ray|WEB[ ._-]?DL|WEB[ ._-]?Rip|WEB|HDTV|DVDRip|BDRip)(?![A-Za-z0-9])'
    if ($source) {
        $source = ($source -replace '[ ._-]','').ToUpperInvariant()
        $source = switch ($source) { 'BLURAY' {'BluRay'} 'WEBDL' {'WEB-DL'} 'WEBRIP' {'WEBRip'} 'WEB' {'WEB'} 'HDTV' {'HDTV'} 'DVDRIP' {'DVDRip'} 'BDRIP' {'BDRip'} }
    }
    if ($profile -eq 'G3MINI' -and $source -eq 'WEB-DL') { $source = 'WEB' }
    # A default source is only a user-proposed tag, not proof of the file's provenance.
    $suggestedSource = if ($source) { $source } else { $defaultSource }
    Write-Host "Source detectee dans le nom : $(if ($source) { $source } else { '(aucune)' })"
    Write-Host "Source proposee : $(if ($suggestedSource) { $suggestedSource } else { '(aucune)' })"
    Write-Host 'Entree = conserver ; WEB, WEB-DL, WEBRip, BluRay, HDTV, DVDRip, BDRip = remplacer ; - = ne pas definir de source.'
    $sourceEntry = if ($batch -and $defaultSource -and (!$source -or $source -ieq $defaultSource)) { '' } else {
        (Read-Host 'Source video (a verifier)').Trim()
    }
    if ($sourceEntry -eq '-') {
        Write-Host 'Source retiree : ce fichier ne sera pas renomme.'
        continue
    }
    if ($sourceEntry) {
        $sourceKey = ($sourceEntry -replace '[ ._-]', '').ToUpperInvariant()
        if (-not $validSources.ContainsKey($sourceKey)) { Write-Warning "Source invalide pour $($file.Name), nom conserve."; continue }
        $source = $validSources[$sourceKey]
    } else { $source = $suggestedSource }
    if (-not $source) {
        Write-Warning "Source non renseignee pour $($file.Name) : nom conserve."
        continue
    }
    $platform = Get-MatchValue $base '(?<![A-Za-z0-9])(NF|AMZN|DSNP|HMAX|ATVP|CR)(?![A-Za-z0-9])'
    if ($source -notin @('WEB','WEB-DL','WEBRip')) { $platform = $null }
    $codec = Get-MatchValue $base '(?<![A-Za-z0-9])(x264|x265|H[ ._-]?264|H[ ._-]?265|AV1)(?![A-Za-z0-9])'
    if ($tech -and $tech.Codec) { $codec = $tech.Codec }
    if ($codec) { $codec = $codec -replace '[ ._-]','' }
    $group = Get-MatchValue $base '(?<![ ._-])[-]([A-Za-z0-9][A-Za-z0-9_-]*)$'
    # Keep an existing group, otherwise suggest the user's own default.
    $suggestedGroup = if ($group) { $group } elseif ($defaultGroup) { $defaultGroup } else { '' }
    Write-Host "Groupe propose : $(if ($suggestedGroup) { $suggestedGroup } else { '(aucun)' })"
    Write-Host 'Entree = conserver la proposition ; - = aucun groupe ; sinon saisir un autre groupe.'
    $groupEntry = if ($batch -and (!$group -or $group -ieq $defaultGroup)) { '' } else { Read-Host 'Groupe / team' }
    if ($groupEntry -eq '-') { $group = $null }
    elseif ([string]::IsNullOrWhiteSpace($groupEntry)) { $group = $suggestedGroup }
    else { $group = $groupEntry.Trim() }
    if ($group -and $group -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_-]*$') {
        Write-Warning "Groupe invalide pour $($file.Name), nom conserve."; continue
    }
    # Do not guess source/platform; group is explicitly accepted or entered by the user.
    if ($profile -eq 'G3MINI') {
        if ($source -eq 'WEB-DL') { $source = 'WEB' }
        if (!$language -or !$resolution -or !$codec -or !$group) {
            Write-Warning "G3MINI : langue, resolution, codec video et team requis. Nom conserve pour $($file.Name)."
            continue
        }

        $audioTag = $null
        if ($tech -and $tech.AudioTrackCount -gt 0 -and $tech.AudioTrackCount -eq $tech.AudioTags.Count) {
            $distinctAudio = @($tech.AudioTags | Select-Object -Unique)
            if ($distinctAudio.Count -eq 1) { $audioTag = $distinctAudio[0] }
        }
        if (!$audioTag) {
            if ($tech -and $tech.AudioTags.Count) {
                Write-Host "Audio detecte : $($tech.AudioTags -join ', ')"
            }
            $audioTag = (Read-Host 'Tag audio verifie (ex. DDP5.1, AAC2.0) / Entree = ignorer le fichier').Trim()
            if ($audioTag -notmatch '^[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z0-9]+)*$') {
                Write-Warning "G3MINI : tag audio absent ou invalide. Nom conserve pour $($file.Name)."
                continue
            }
        }
        $parts = @($title,$seriesYear,$number,$language,$resolution,$source,$audioTag,$codec) | Where-Object { $_ }
    } else {
        $parts = @($title,$number,$language,$resolution,$platform,$source,$codec) | Where-Object { $_ }
    }
    $proposed = ($parts -join '.') + $(if ($group) { '-'+$group } else { '' }) + $file.Extension
    if ($proposed -ieq $file.Name) { Write-Host 'Nom deja conforme : aucune modification.'; continue }
    if ($proposed -match '[\\/:*?"<>|]') { Write-Warning "Nom invalide : $proposed"; continue }
    $plan += [pscustomobject]@{Original=$file;Name=$proposed;Path=(Join-Path $root.FullName $proposed)}
}
if (-not $plan.Count) { Write-Host 'Aucun renommage suffisamment fiable propose.'; return }
$duplicate = @($plan | Group-Object -Property Name | Where-Object {$_.Count -gt 1})
$conflicts = @($plan | Where-Object { Test-Path -LiteralPath $_.Path })
if ($duplicate.Count -or $conflicts.Count) {
    Write-Warning 'Des noms cibles sont en double ou existent deja. Aucun renommage applique.'
    foreach ($p in $plan) { Write-Host "$($p.Original.Name) -> $($p.Name)" }
    return
}
Write-Host "`n--- APERCU : AUCUN FICHIER ENCORE MODIFIE ---" -ForegroundColor Cyan
foreach ($p in $plan) { Write-Host "$($p.Original.Name) -> $($p.Name)" }
Write-Host "`nVerifie les noms proposes avant de confirmer."
if ((Read-Host 'Tape oui pour appliquer, ou Entree pour annuler').Trim() -ine 'oui') { Write-Host 'Annule : aucun fichier modifie.'; return }
foreach ($p in $plan) {
    if (Test-Path -LiteralPath $p.Path) { throw "Le nom cible existe maintenant : $($p.Path). Arret pour eviter un ecrasement." }
    Rename-Item -LiteralPath $p.Original.FullName -NewName $p.Name -ErrorAction Stop
}
Write-Host "Termine : $($plan.Count) fichier(s) renomme(s)."
} catch {
    if (-not $directConsole) { throw }
    Write-Host "Renommage interrompu : $($_.Exception.Message)" -ForegroundColor Red
} finally {
    if ($directConsole) { [void](Read-Host 'Appuyez sur Entree pour fermer la fenetre') }
}

param(
  [string]$Camera = "192.168.1.117",
  [string]$User = "admin",
  [Parameter(Mandatory = $true)][string]$Password,
  [string]$Track = "101",
  [string]$Start = "2026-08-24T00:00:00+02:00",
  [string]$End = "2026-08-24T12:00:00+02:00",
  [string]$OutDir = ".\hikvision_2026-08-24_morning",
  [switch]$PlanOnly
)

$ErrorActionPreference = "Stop"

function Invoke-CameraXmlPost {
  param(
    [string]$Path,
    [string]$Body,
    [int]$TimeoutSeconds = 60
  )

  $url = "http://$Camera$Path"
  $auth = "$User`:$Password"
  $Body | curl.exe --digest -u $auth --connect-timeout 5 --max-time $TimeoutSeconds -sS `
    -H "Content-Type: application/xml" -X POST --data-binary "@-" $url
}

function Get-HikvisionClips {
  $clips = New-Object System.Collections.Generic.List[object]

  for ($pos = 0; $pos -lt 5000; $pos += 100) {
    $body = @"
<?xml version="1.0" encoding="UTF-8"?>
<CMSearchDescription>
  <searchID>morning-$pos</searchID>
  <trackList><trackID>$Track</trackID></trackList>
  <timeSpanList>
    <timeSpan>
      <startTime>$Start</startTime>
      <endTime>$End</endTime>
    </timeSpan>
  </timeSpanList>
  <maxResults>100</maxResults>
  <searchResultPostion>$pos</searchResultPostion>
  <metadataList>
    <metadataDescriptor>//recordType.meta.std-cgi.com</metadataDescriptor>
  </metadataList>
</CMSearchDescription>
"@

    [xml]$xml = Invoke-CameraXmlPost -Path "/ISAPI/ContentMgmt/search" -Body $body
    $ns = New-Object System.Xml.XmlNamespaceManager($xml.NameTable)
    $ns.AddNamespace("h", "http://www.hikvision.com/ver20/XMLSchema")

    $items = $xml.SelectNodes("//h:searchMatchItem", $ns)
    if ($items.Count -eq 0) {
      break
    }

    foreach ($item in $items) {
      $uri = $item.SelectSingleNode("h:mediaSegmentDescriptor/h:playbackURI", $ns).InnerText
      $size = 0L
      if ($uri -match "size=(\d+)") {
        $size = [int64]$Matches[1]
      }

      $clips.Add([pscustomobject]@{
        Index = $clips.Count + 1
        StartUtc = $item.SelectSingleNode("h:timeSpan/h:startTime", $ns).InnerText
        EndUtc = $item.SelectSingleNode("h:timeSpan/h:endTime", $ns).InnerText
        SizeBytes = $size
        PlaybackURI = $uri
      })
    }

    $statusNode = $xml.SelectSingleNode("//h:responseStatusStrg", $ns)
    if ($null -eq $statusNode -or $statusNode.InnerText -ne "MORE") {
      break
    }
  }

  $clips
}

function Convert-ClipName {
  param([object]$Clip)

  $start = ([datetime]$Clip.StartUtc).ToUniversalTime().ToString("yyyyMMdd_HHmmss")
  $end = ([datetime]$Clip.EndUtc).ToUniversalTime().ToString("HHmmss")
  "{0:D4}_{1}Z-{2}Z.mp4" -f $Clip.Index, $start, $end
}

$clips = @(Get-HikvisionClips)
$totalBytes = ($clips | Measure-Object -Property SizeBytes -Sum).Sum
if ($null -eq $totalBytes) {
  $totalBytes = 0
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$manifest = Join-Path $OutDir "manifest.csv"
$clips | Export-Csv -NoTypeInformation -Path $manifest

$driveName = (Split-Path -Qualifier (Resolve-Path $OutDir)).TrimEnd(":")
$freeBytes = (Get-PSDrive -Name $driveName).Free
[pscustomobject]@{
  Clips = $clips.Count
  FirstUtc = ($clips | Select-Object -First 1).StartUtc
  LastUtc = ($clips | Select-Object -Last 1).EndUtc
  TotalGB = [math]::Round($totalBytes / 1GB, 2)
  FreeGB = [math]::Round($freeBytes / 1GB, 2)
  Manifest = (Resolve-Path $manifest).Path
} | Format-List

if ($PlanOnly) {
  exit 0
}

if ($totalBytes -gt ($freeBytes * 0.95)) {
  throw "Not enough free disk space for the full download. Required about $([math]::Round($totalBytes / 1GB, 2)) GB; free about $([math]::Round($freeBytes / 1GB, 2)) GB."
}

foreach ($clip in $clips) {
  $file = Join-Path $OutDir (Convert-ClipName -Clip $clip)
  if ((Test-Path $file) -and ((Get-Item $file).Length -ge $clip.SizeBytes)) {
    Write-Host "Skipping existing $file"
    continue
  }

  $body = @"
<?xml version="1.0" encoding="UTF-8"?>
<downloadRequest>
  <playbackURI>$([System.Security.SecurityElement]::Escape($clip.PlaybackURI))</playbackURI>
</downloadRequest>
"@

  Write-Host "Downloading $($clip.Index)/$($clips.Count): $file"
  $url = "http://$Camera/ISAPI/ContentMgmt/download"
  $auth = "$User`:$Password"
  $body | curl.exe --digest -u $auth --connect-timeout 5 --max-time 0 --fail --location `
    -H "Content-Type: application/xml" -X POST --data-binary "@-" -o $file $url
}

# Windows PowerShell 5.1. Run only from a trusted, locally generated kit.
[CmdletBinding()]
param([switch]$CheckPackage, [switch]$ValidateOnly, [switch]$CurrentSection, [string]$OutputPath)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$ns = 'http://schemas.microsoft.com/office/onenote/2013/onenote'

function Read-PageXml([string]$text) {
    $document = [xml]::new()
    $document.XmlResolver = $null
    if ($text.Contains('<!DOCTYPE')) { throw 'Unexpected XML document type.' }
    $document.LoadXml($text)
    if ($document.DocumentElement.NamespaceURI -ne $ns -or $document.DocumentElement.LocalName -ne 'Page') {
        throw 'Invalid OneNote page.'
    }
    return $document
}

function Get-InkCount([xml]$page) {
    $total = 0
    foreach ($node in $page.SelectNodes("//*[local-name()='InkDrawing' or local-name()='InkWord']/*[local-name()='Data']")) {
        $stream = [IO.MemoryStream]::new([Convert]::FromBase64String($node.InnerText), $false)
        try {
            $ink = [System.Windows.Ink.StrokeCollection]::new($stream)
            $total += $ink.Count
        } finally { $stream.Dispose() }
    }
    return $total
}

function Test-Content([xml]$page, $row) {
    $pictures = $page.GetElementsByTagName('Image', $ns).Count
    $bgCount = if ($null -ne $row.PSObject.Properties['backgrounds']) { [int]$row.backgrounds } else { [int]($row.background -ne 'none') }
    $expected = [int]$row.images + $bgCount
    if ($pictures -ne $expected) {
        throw "Page $($row.source_page) expected $expected pictures, found $pictures."
    }
    if (!$CheckPackage) {
        $n = Get-InkCount $page
        if ($n -ne [int]$row.strokes) {
            throw "Page $($row.source_page) expected $($row.strokes) strokes, found $n."
        }
    }
}

function Get-Template($row, [int]$index) {
    $name = 'pages/{0:D6}.xml' -f $index
    if ($row.file -cne $name) { throw "Invalid page order at $index." }
    $bytes = [IO.File]::ReadAllBytes((Join-Path $PSScriptRoot $name))
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $digest = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
    if ($digest -ne $row.sha256) { throw "Damaged page $index. Extract the full kit again." }
    $page = Read-PageXml ([Text.Encoding]::UTF8.GetString($bytes))
    if ($page.DocumentElement.HasAttribute('ID')) { throw 'Expected a new page template.' }
    foreach ($node in $page.SelectNodes('//*')) {
        if ($node.NamespaceURI -ne $ns -or $node.LocalName -notin @(
            'Page','PageSettings','Title','OE','T','Image','InkDrawing','Position','Size','Data')) {
            throw "Invalid template element on page $index."
        }
    }
    return $page
}

function Write-Section($app, $book) {
    [string]$section = ''
    if ($CurrentSection -and $OutputPath) { throw 'Choose one output destination.' }
    if ($CurrentSection) {
        $section = $app.Windows.CurrentWindow.CurrentSectionId
        if (!$section) { throw 'Open a writable target section in OneNote first.' }
        [string]$hierarchy = ''
        $app.GetHierarchy($section, 0, [ref]$hierarchy, 2)
        $name = ([xml]$hierarchy).DocumentElement.GetAttribute('name')
        Write-Host "Add $($book.pages.Count) new pages to [$name]? This section may sync to the cloud."
        if ((Read-Host 'Type ADD to confirm') -cne 'ADD') { throw 'Cancelled before writing.' }
    } else {
        $base = ([string]$book.title -replace '[\x00-\x1F<>:"/\\|?*#%&{}~]', '_').Trim(' ', '.')
        if (!$base) { $base = 'StarNote' }
        if ($base.Length -gt 56) { $base = $base.Substring(0, 56) }
        $id = [guid]::NewGuid().ToString('N').Substring(0, 8)
        $output = Join-Path $PSScriptRoot ("{0}-{1}.one" -f $base, $id)
        if ($OutputPath) {
            $output = [IO.Path]::GetFullPath($OutputPath)
            if ([IO.Path]::GetExtension($output) -ne '.one') { throw 'Expected a .one output file.' }
        }
        if (Test-Path -LiteralPath $output) { throw 'Destination already exists.' }
        Write-Host "Creating a new local section at $output"
        $app.OpenHierarchy($output, '', [ref]$section, 3)
    }
    if (!$section) { throw 'OneNote did not return a section ID.' }
    $i = 0
    foreach ($row in $book.pages) {
        $i++
        Write-Host "Importing $i/$($book.pages.Count), source page $($row.source_page)"
        $page = Get-Template $row $i
        [string]$pageId = ''
        $app.CreateNewPage($section, [ref]$pageId, 1)
        if (!$pageId) { throw 'OneNote did not create a new page.' }
        $page.DocumentElement.SetAttribute('ID', $pageId)
        $app.UpdatePageContent($page.OuterXml, [datetime]::FromOADate(0), 2, $false)
        [string]$saved = ''
        $app.GetPageContent($pageId, [ref]$saved, 1, 2)
        Test-Content (Read-PageXml $saved) $row
        Write-Host "Verified $($row.strokes) strokes by OneNote readback."
    }
    Write-Host 'Finished. Try the lasso and stroke eraser before migrating more pages.'
}

$book = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'inkbridge-onenote.json') | ConvertFrom-Json
if ($book.format -cne 'inkbridge-onenote/1' -or !$book.pages.Count) { throw 'Invalid or empty import kit.' }
if (!$CheckPackage) { Add-Type -AssemblyName PresentationCore }
$i = 0
foreach ($row in $book.pages) {
    $i++
    Test-Content (Get-Template $row $i) $row
}
Write-Host "Preflight passed for $i page(s)."
if ($CheckPackage -or $ValidateOnly) { return }
$app = New-Object -ComObject OneNote.Application
try {
    Write-Section $app $book
} catch {
    Write-Warning 'Stopped. Any partial section/pages remain in OneNote. Check them before retrying.'
    throw
} finally {
    [void][Runtime.InteropServices.Marshal]::ReleaseComObject($app)
}

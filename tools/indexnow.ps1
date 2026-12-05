# Notifies IndexNow search engines (Bing, Yandex, Naver, Seznam, Yep, ...) that pages changed,
# so they are crawled within minutes instead of days. Google does not use IndexNow - use
# Google Search Console for Google (see README "Search engines").
#
#   .\tools\indexnow.ps1                 # submit both sites
#
# Each site hosts its key file at <site>/<key>.txt (committed in that repo). Run this after a push
# once GitHub Pages has finished deploying.
$ErrorActionPreference = "Stop"

$sites = @(
    @{ Base = "https://saivaibhavv.github.io/Chrome-Cast-For-Windows/"; Key = "1e13dbdbd6fd74811f876573d0cc69be";
       Urls = @("https://saivaibhavv.github.io/Chrome-Cast-For-Windows/") },
    @{ Base = "https://saivaibhavv.github.io/picode-apps/"; Key = "743057dd2039887783146fc5b56dd6c0";
       Urls = @("https://saivaibhavv.github.io/picode-apps/") }
)

foreach ($s in $sites) {
    $keyUrl = "$($s.Base)$($s.Key).txt"
    try {
        $live = (Invoke-WebRequest $keyUrl -UseBasicParsing).Content.Trim()
    } catch {
        Write-Warning "Key file not live yet: $keyUrl (push and wait for GitHub Pages to deploy)"
        continue
    }
    if ($live -ne $s.Key) { Write-Warning "Key mismatch at $keyUrl"; continue }

    $body = @{
        host        = "saivaibhavv.github.io"
        key         = $s.Key
        keyLocation = $keyUrl
        urlList     = $s.Urls
    } | ConvertTo-Json
    $r = Invoke-WebRequest "https://api.indexnow.org/indexnow" -Method Post -Body $body `
        -ContentType "application/json; charset=utf-8" -UseBasicParsing
    Write-Host ("{0}  ->  HTTP {1}" -f $s.Base, $r.StatusCode)   # 200/202 = accepted
}

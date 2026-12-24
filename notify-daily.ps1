#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Login','Failure','Clear')][string] $Kind,
    [Parameter(Mandatory)][ValidatePattern('\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z')][string] $GameDay,
    [Parameter(Mandatory)][ValidatePattern('\A(?:[0-9]+|unconfigured)\z')][string] $Instance,
    [string] $Ticket,
    [switch] $FallbackShown,
    [ValidateSet('Config','Maa','Emulator','Game','Home','StartUp','Tasks','Resources','Shutdown','Device',
                 'Resolution','Fight','Recruit','Infrast','Mall','Award','Visit')][string] $Stage = 'Tasks'
)

$ErrorActionPreference = 'Stop'
$appId = 'MaaAutomatesDailies.Launcher'
$launcher = Join-Path (Split-Path -Parent $PSScriptRoot) 'MaaAutomatesDailies.exe'
$route = Get-Item -LiteralPath 'HKCU:\Software\Classes\maaautomatesdailies\shell\open\command' -ErrorAction SilentlyContinue
if (!$route -or $route.GetValue('') -ine ('"{0}" --from-notification' -f $launcher)) {
    [Console]::Error.WriteLine('This installation has no registered notification identity.')
    exit 3
}
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
# A short opaque group fits the Windows notification history and isolates instances.
$hash = [Security.Cryptography.SHA256]::Create()
try {
    $bytes = [Text.Encoding]::UTF8.GetBytes($GameDay + '/' + $Instance.TrimStart('0'))
    $group = [BitConverter]::ToString($hash.ComputeHash($bytes), 0, 8).Replace('-', '')
} finally { $hash.Dispose() }
if ($Kind -eq 'Clear') {
    [Windows.UI.Notifications.ToastNotificationManager]::History.RemoveGroup($group, $appId)
    return
}
$launch = 'maaautomatesdailies:open'
$expires = [DateTimeOffset]::Now.AddDays(1)
$manualFallback = $false
if ($Kind -eq 'Login') {
    $title = '明日方舟日常需要登录'
    $body = '请在模拟器中登录明日方舟并进入游戏首页，然后打开启动器，点「去登录」。'
    if ($Ticket) {
        $day = [datetime]::MinValue
        if ($Ticket -cnotmatch '\A[0-9a-f]{32}\z' -or $Instance -cnotmatch '\A(?:0|[1-9][0-9]{0,8})\z' -or
            ![datetime]::TryParseExact($GameDay, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture,
                                      [Globalization.DateTimeStyles]::None, [ref]$day)) {
            throw 'Invalid login notification ticket or target.'
        }
        # The game day labelled by GameDay ends the following day at 04:00 UTC+8.
        $expires = [DateTimeOffset]::new($day.AddDays(1).AddHours(4), [TimeSpan]::FromHours(8))
        $loginRoute = Get-Item -LiteralPath 'HKCU:\Software\Classes\maaautomatesdailies-login\shell\open\command' -ErrorAction SilentlyContinue
        if ($loginRoute -and $loginRoute.GetValue('') -ieq ('"{0}" --resume-notification "%1"' -f $launcher)) {
            $launch = "maaautomatesdailies-login:resume/$GameDay/$Instance/$Ticket"
            if ($Stage -eq 'Home') {
                $title = '仍在等待明日方舟首页'
                $body = '点击可再次打开模拟器，继续等候 30 分钟。已登录时请收起公告，或切换到日间主题。'
            } else {
                $body = '点击打开模拟器。在游戏里完成登录或验证，收起公告并停在首页，日常会自动继续。'
            }
        } else {
            if ($FallbackShown) { exit 4 }
            $manualFallback = $true
        }
    }
} else {
    $messagesPath = Join-Path $PSScriptRoot 'messages.json'
    $entry = $null
    if (Test-Path -LiteralPath $messagesPath -PathType Leaf) {
        try {
            $catalog = ConvertFrom-Json -InputObject (Get-Content -Raw -Encoding UTF8 -LiteralPath $messagesPath)
            $prop = $catalog.PSObject.Properties[$Stage]
            if ($null -ne $prop) { $entry = $prop.Value }
        } catch { }
    }
    $title = if ($entry -and $entry.PSObject.Properties['notify_title'] -and $entry.notify_title) {
        $entry.notify_title
    } elseif ($Stage -eq 'Shutdown') {
        '模拟器未能正常关闭'
    } else {
        '明日方舟日常未完成'
    }
    $body = if ($entry -and $entry.PSObject.Properties['advice'] -and $entry.advice) {
        $entry.advice
    } else {
        '遇到了意外问题。请打开启动器重试，或导出诊断包用于排查。'
    }
}

[void][Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType=WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId)
try { $setting = $notifier.get_Setting() }
catch {
    # Windows creates the user notification record on this app's first Show.
    if ($_.Exception.GetBaseException().HResult -ne -2147023728) { throw } # ERROR_NOT_FOUND
    $setting = $null
}
if ($null -ne $setting -and $setting -ne 'Enabled') {
    [Console]::Error.WriteLine("Windows notification setting: $setting")
    exit 2
}
$xml = [Windows.Data.Xml.Dom.XmlDocument]::new()
$xml.LoadXml('<toast activationType="protocol"><visual><binding template="ToastGeneric"><text/><text/></binding></visual></toast>')
$xml.DocumentElement.SetAttribute('launch', $launch)
$lines = $xml.GetElementsByTagName('text')
[void]$lines.Item(0).AppendChild($xml.CreateTextNode($title))
[void]$lines.Item(1).AppendChild($xml.CreateTextNode($body))
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$toast.Group = $group
$toast.Tag = if ($Kind -eq 'Login') { 'Login' } else { 'Fail-' + $Stage }
$toast.ExpirationTime = $expires
$notifier.Show($toast)
if ($null -eq $setting -and $notifier.get_Setting() -ne 'Enabled') { exit 2 }
if ($manualFallback) { exit 4 }

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
if ($request.id -cnotmatch '^cm1b-vault-[0-9a-f]{24}$' -or
    $request.operation -cnotin @('status', 'set', 'remove')) {
    throw 'Unexpected CM1B scheduler request'
}

$name = $request.id
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$task = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue

function Read-Time($item) {
    if ($item.Triggers[0].StartBoundary -cmatch '^\d{4}-\d{2}-\d{2}T(\d{2}:\d{2}):00$') { return $Matches[1] }
    return $null
}

function Match-Task($item, $plan) {
    if ($null -eq $item -or $null -eq $plan -or $item.Actions.Count -ne 1 -or $item.Triggers.Count -ne 1) {
        return $false
    }
    $action = $item.Actions[0]
    $trigger = $item.Triggers[0]
    $principal = $item.Principal.UserId
    if ($principal -notmatch '^S-1-' -and $principal) {
        try {
            $principal = ([Security.Principal.NTAccount]::new($principal)).Translate(
                [Security.Principal.SecurityIdentifier]).Value
        } catch { return $false }
    }
    return ($principal -eq $identity.User.Value -and $item.Principal.LogonType -eq 'Interactive' -and
        $item.Principal.RunLevel -eq 'Limited' -and
        $item.Description -ceq "CM1B daily backup $($plan.owner)" -and
        $action.CimClass.CimClassName -eq 'MSFT_TaskExecAction' -and
        $action.Execute -ceq $plan.argv[0] -and $action.Arguments -ceq $plan.arguments -and
        -not $action.WorkingDirectory -and
        $trigger.CimClass.CimClassName -eq 'MSFT_TaskDailyTrigger' -and $trigger.Enabled -and
        $trigger.DaysInterval -eq 1 -and -not $trigger.EndBoundary -and
        -not $trigger.Repetition.Interval -and $trigger.RandomDelay -in @($null, '', 'PT0S') -and
        $item.Settings.MultipleInstances -eq 'IgnoreNew' -and
        (Read-Time $item) -ceq $plan.time)
}

try {
    if ($task -and -not (Match-Task $task $request.before)) {
        throw 'A different or edited scheduler job uses this name'
    }
    if ($request.operation -ne 'status' -and $task.State -eq 'Running') {
        throw 'The backup job is running. Try again when it finishes'
    }
    if ($request.operation -eq 'set' -and (
        -not (Match-Task $task $request.after) -or -not $task.Settings.Enabled)) {
        $plan = $request.after
        $culture = [Globalization.CultureInfo]::InvariantCulture
        $clock = [datetime]::ParseExact($plan.time, 'HH:mm', $culture)
        $now = Get-Date
        $at = $now.Date.Add($clock.TimeOfDay)
        if ($at -le $now) { $at = $at.AddDays(1) }
        $action = New-ScheduledTaskAction -Execute $plan.argv[0] -Argument $plan.arguments
        $when = New-ScheduledTaskTrigger -Daily -At $at
        # The cmdlet supplies a UTC boundary. An unzoned boundary follows the user's local clock.
        $when.StartBoundary = $at.ToString("yyyy-MM-dd'T'HH:mm:ss", $culture)
        $principal = New-ScheduledTaskPrincipal -UserId $identity.User.Value -LogonType Interactive -RunLevel Limited
        $controls = @{
            StartWhenAvailable = $true; MultipleInstances = 'IgnoreNew'
            AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true
            ExecutionTimeLimit = New-TimeSpan -Hours 2
        }
        $settings = New-ScheduledTaskSettingsSet @controls
        $previous = if ($task) { Export-ScheduledTask -InputObject $task }
        try {
            $definition = @{
                TaskName = $name; TaskPath = '\'; Action = $action; Trigger = $when; Principal = $principal
                Settings = $settings; Description = "CM1B daily backup $($plan.owner)"
            }
            if ($task) { $definition.Force = $true }
            Register-ScheduledTask @definition | Out-Null
            $task = Get-ScheduledTask -TaskName $name -TaskPath '\'
            if (-not (Match-Task $task $plan) -or -not $task.Settings.Enabled) {
                throw 'Could not verify the registered daily backup'
            }
        } catch {
            $current = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
            if ($current -and $current.Description -ceq "CM1B daily backup $($plan.owner)") {
                if ($previous) {
                    Register-ScheduledTask -TaskName $name -TaskPath '\' -Xml $previous -Force | Out-Null
                } else {
                    Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
                }
            }
            throw
        }
    }
    if ($request.operation -eq 'remove' -and $task) {
        Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
        $task = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
        if ($task) { throw 'Could not verify removal of the daily backup' }
    }
    $info = if ($task) { Get-ScheduledTaskInfo -InputObject $task }
    $active = [bool]($task -and $task.Settings.Enabled)
    $next = $null
    $last = $null
    $exitCode = $null
    if ($task) {
        if ($active -and $info.NextRunTime -and $info.NextRunTime.Year -gt 2000) { $next = $info.NextRunTime.ToString('o') }
        $exitCode = $info.LastTaskResult
        if ($info.LastRunTime -and $info.LastRunTime.Year -gt 2000) { $last = $info.LastRunTime.ToString('o') }
    }
    [ordered]@{
        registered = [bool]$task
        active = $active
        next_run = $next
        last_run = $last
        last_exit = $exitCode
    } | ConvertTo-Json -Compress
} catch {
    [Console]::Error.WriteLine("CM1B: " + $_.Exception.Message)
    exit 1
}

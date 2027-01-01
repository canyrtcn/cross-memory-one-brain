$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
if ($request.id -cnotmatch '^cm1b-(vault|drive|archive)-[0-9a-f]{24}$' -or
    $request.operation -cnotin @('status', 'set', 'remove', 'refresh')) {
    throw 'Unexpected CM1B scheduler request'
}

$name = $request.id
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$task = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue

$dayNames = @{
    'Sun' = 'Sunday'; 'Mon' = 'Monday'; 'Tue' = 'Tuesday'; 'Wed' = 'Wednesday'
    'Thu' = 'Thursday'; 'Fri' = 'Friday'; 'Sat' = 'Saturday'
}
$dayBits = @{
    'Sun' = 1; 'Mon' = 2; 'Tue' = 4; 'Wed' = 8; 'Thu' = 16; 'Fri' = 32; 'Sat' = 64
}

function Plan-Frequency($plan) {
    if ($null -ne $plan.PSObject.Properties['frequency'] -and $plan.frequency) { return [string]$plan.frequency }
    return 'daily'
}

function Plan-Weekday($plan) {
    if ($null -ne $plan.PSObject.Properties['weekday'] -and $plan.weekday) { return [string]$plan.weekday }
    return 'Sun'
}

function Plan-Day($plan) {
    if ($null -ne $plan.PSObject.Properties['day'] -and $plan.day) { return [int]$plan.day }
    return 1
}

function Plan-Description($plan) {
    if ($null -ne $plan.PSObject.Properties['description'] -and $plan.description) {
        return "$($plan.description) $($plan.owner)"
    }
    return "CM1B daily backup $($plan.owner)"
}

function Read-TriggerTime($trigger) {
    if ($trigger.StartBoundary -cmatch '^\d{4}-\d{2}-\d{2}T(\d{2}:\d{2}):00(?:Z|[+-]\d{2}:\d{2})?$') { return $Matches[1] }
    return $null
}

function Second-Time([string]$hhmm) {
    $culture = [Globalization.CultureInfo]::InvariantCulture
    $clock = [datetime]::ParseExact($hhmm, 'HH:mm', $culture)
    return $clock.AddHours(12).ToString('HH:mm', $culture)
}

function Match-Triggers($triggers, $plan) {
    $freq = Plan-Frequency $plan
    if ($freq -eq 'daily') {
        if ($triggers.Count -ne 1) { return $false }
        $t = $triggers[0]
        return ($t.CimClass.CimClassName -eq 'MSFT_TaskDailyTrigger' -and $t.Enabled -and
            $t.DaysInterval -eq 1 -and -not $t.EndBoundary -and
            -not $t.Repetition.Interval -and $t.RandomDelay -in @($null, '', 'PT0S') -and
            (Read-TriggerTime $t) -ceq $plan.time)
    }
    if ($freq -eq 'twice_daily') {
        if ($triggers.Count -ne 2) { return $false }
        $expected = @($plan.time, (Second-Time $plan.time)) | Sort-Object
        $actual = @()
        foreach ($t in $triggers) {
            if ($t.CimClass.CimClassName -ne 'MSFT_TaskDailyTrigger' -or -not $t.Enabled -or
                $t.DaysInterval -ne 1 -or $t.EndBoundary -or $t.Repetition.Interval -or
                $t.RandomDelay -notin @($null, '', 'PT0S')) { return $false }
            $actual += (Read-TriggerTime $t)
        }
        $actual = $actual | Sort-Object
        return ($actual[0] -ceq $expected[0] -and $actual[1] -ceq $expected[1])
    }
    if ($freq -eq 'weekly') {
        if ($triggers.Count -ne 1) { return $false }
        $t = $triggers[0]
        $wd = Plan-Weekday $plan
        return ($t.CimClass.CimClassName -eq 'MSFT_TaskWeeklyTrigger' -and $t.Enabled -and
            $t.WeeksInterval -eq 1 -and [int]$t.DaysOfWeek -eq $dayBits[$wd] -and
            -not $t.EndBoundary -and -not $t.Repetition.Interval -and
            (Read-TriggerTime $t) -ceq $plan.time)
    }
    if ($freq -eq 'monthly') {
        if ($triggers.Count -ne 1) { return $false }
        $t = $triggers[0]
        $dom = Plan-Day $plan
        $bit = [int][math]::Pow(2, $dom - 1)
        return ($t.CimClass.CimClassName -eq 'MSFT_TaskMonthlyTrigger' -and $t.Enabled -and
            [int]$t.DaysOfMonth -eq $bit -and [int]$t.MonthsOfYear -eq 4095 -and
            -not $t.EndBoundary -and -not $t.Repetition.Interval -and
            (Read-TriggerTime $t) -ceq $plan.time)
    }
    return $false
}

function Match-Task($item, $plan) {
    if ($null -eq $item -or $null -eq $plan -or $item.Actions.Count -ne 1) {
        return $false
    }
    $action = $item.Actions[0]
    $principal = $item.Principal.UserId
    if ($principal -notmatch '^S-1-' -and $principal) {
        try {
            $principal = ([Security.Principal.NTAccount]::new($principal)).Translate(
                [Security.Principal.SecurityIdentifier]).Value
        } catch { return $false }
    }
    return ($principal -eq $identity.User.Value -and $item.Principal.LogonType -eq 'Interactive' -and
        $item.Principal.RunLevel -eq 'Limited' -and
        $item.Description -ceq (Plan-Description $plan) -and
        $action.CimClass.CimClassName -eq 'MSFT_TaskExecAction' -and
        $action.Execute -ceq $plan.argv[0] -and $action.Arguments -ceq $plan.arguments -and
        -not $action.WorkingDirectory -and
        (Match-Triggers @($item.Triggers) $plan) -and
        $item.Settings.MultipleInstances -eq 'IgnoreNew')
}

function Build-Triggers($plan) {
    $culture = [Globalization.CultureInfo]::InvariantCulture
    $clock = [datetime]::ParseExact($plan.time, 'HH:mm', $culture)
    $now = Get-Date
    $at = $now.Date.Add($clock.TimeOfDay)
    if ($at -le $now) { $at = $at.AddDays(1) }
    $freq = Plan-Frequency $plan
    if ($freq -eq 'daily') {
        $when = New-ScheduledTaskTrigger -Daily -At $at
        $when.StartBoundary = $at.ToString("yyyy-MM-dd'T'HH:mm:ss", $culture)
        return @($when)
    }
    if ($freq -eq 'twice_daily') {
        $at2 = $at.AddHours(12)
        $w1 = New-ScheduledTaskTrigger -Daily -At $at
        $w1.StartBoundary = $at.ToString("yyyy-MM-dd'T'HH:mm:ss", $culture)
        $w2 = New-ScheduledTaskTrigger -Daily -At $at2
        $w2.StartBoundary = $at2.ToString("yyyy-MM-dd'T'HH:mm:ss", $culture)
        return @($w1, $w2)
    }
    if ($freq -eq 'weekly') {
        $wd = Plan-Weekday $plan
        $when = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $dayNames[$wd] -At $at
        $when.StartBoundary = $at.ToString("yyyy-MM-dd'T'HH:mm:ss", $culture)
        return @($when)
    }
    if ($freq -eq 'monthly') {
        $dom = Plan-Day $plan
        $bit = [uint32][math]::Pow(2, $dom - 1)
        $cimClass = Get-CimClass -ClassName MSFT_TaskMonthlyTrigger -Namespace Root/Microsoft/Windows/TaskScheduler
        $when = New-CimInstance -CimClass $cimClass -ClientOnly
        $when.Enabled = $true
        $when.DaysOfMonth = $bit
        $when.MonthsOfYear = [uint16]4095
        $when.StartBoundary = $at.ToString("yyyy-MM-dd'T'HH:mm:ss", $culture)
        return @($when)
    }
    throw "Unsupported CM1B schedule frequency: $freq"
}

try {
    if ($task -and -not (Match-Task $task $request.before)) {
        throw 'A different or edited scheduler job uses this name'
    }
    if ($request.operation -ne 'status' -and $task.State -eq 'Running') {
        throw 'The scheduled job is running. Try again when it finishes'
    }
    if ($request.operation -eq 'refresh') {
        if ($name -notlike 'cm1b-archive-*' -or -not $task -or $task.State -ne 'Ready' -or
            -not $task.Settings.Enabled -or $request.before.owner -cne $request.after.owner -or
            -not (Match-Triggers @($task.Triggers) $request.after)) {
            throw 'Archive schedule is not ready for a package change'
        }
        # Preserve trigger boundaries, principal, settings and disabled state.
        $original = $task.Actions
        $action = New-ScheduledTaskAction -Execute $request.after.argv[0] -Argument $request.after.arguments
        Set-ScheduledTask -TaskName $name -TaskPath '\' -Action $action | Out-Null
        $task = Get-ScheduledTask -TaskName $name -TaskPath '\'
        if (-not (Match-Task $task $request.after)) {
            if ($task.State -eq 'Ready' -and $task.Actions.Count -eq 1 -and
                $task.Actions[0].Execute -ceq $request.after.argv[0] -and
                $task.Actions[0].Arguments -ceq $request.after.arguments -and
                $task.Description -ceq (Plan-Description $request.before)) {
                Set-ScheduledTask -TaskName $name -TaskPath '\' -Action $original | Out-Null
            }
            throw 'Could not verify the archive scheduler runtime'
        }
    }
    if ($request.operation -eq 'set' -and (
        -not (Match-Task $task $request.after) -or -not $task.Settings.Enabled)) {
        $plan = $request.after
        $desc = Plan-Description $plan
        $action = New-ScheduledTaskAction -Execute $plan.argv[0] -Argument $plan.arguments
        $triggers = Build-Triggers $plan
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
                TaskName = $name; TaskPath = '\'; Action = $action; Trigger = $triggers; Principal = $principal
                Settings = $settings; Description = $desc
            }
            if ($task) { $definition.Force = $true }
            Register-ScheduledTask @definition | Out-Null
            $task = Get-ScheduledTask -TaskName $name -TaskPath '\'
            if (-not (Match-Task $task $plan) -or -not $task.Settings.Enabled) {
                throw 'Could not verify the registered CM1B schedule'
            }
        } catch {
            $current = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
            if ($current -and $current.Description -ceq $desc) {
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
        if ($task) { throw 'Could not verify removal of the scheduled job' }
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
        running = [bool]($task -and $task.State -in @('Running', 'Queued'))
        active = $active
        next_run = $next
        last_run = $last
        last_exit = $exitCode
    } | ConvertTo-Json -Compress
} catch {
    [Console]::Error.WriteLine("CM1B: " + $_.Exception.Message)
    exit 1
}

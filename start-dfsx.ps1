$base = "C:\Users\ahmad\OneDrive\Documents\SEMESTER 5\Komputasi Parallel & Terdistribusi\UAS\UAS_KPT_DFS-X"
Set-Location $base
New-Item -ItemType Directory -Force -Path "$base\logs" | Out-Null
$dataRoot = "C:\Users\ahmad\dfsx-data"
New-Item -ItemType Directory -Force -Path "$dataRoot\dn1", "$dataRoot\dn2", "$dataRoot\dn3", "$dataRoot\master" | Out-Null
Remove-Item -Recurse -Force "$dataRoot\dn1\*", "$dataRoot\dn2\*", "$dataRoot\dn3\*", "$dataRoot\master\*" -ErrorAction SilentlyContinue
# Matikan server DFS-X lama di port 5000-5003 kalau ada, supaya tidak bentrok port
foreach ($p in 5000,5001,5002,5003) {
  try {
    $conns = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }
  } catch {}
}
Start-Sleep -Seconds 2
$env:PORT = "5001"; $env:NODE_ID = "node1"; $env:DATA_DIR = "$dataRoot\dn1"
Start-Process python -ArgumentList "datanode\app.py" -WorkingDirectory $base -RedirectStandardOutput "$base\logs\dn1.log" -RedirectStandardError "$base\logs\dn1.err.log" -WindowStyle Hidden
$env:PORT = "5002"; $env:NODE_ID = "node2"; $env:DATA_DIR = "$dataRoot\dn2"
Start-Process python -ArgumentList "datanode\app.py" -WorkingDirectory $base -RedirectStandardOutput "$base\logs\dn2.log" -RedirectStandardError "$base\logs\dn2.err.log" -WindowStyle Hidden
$env:PORT = "5003"; $env:NODE_ID = "node3"; $env:DATA_DIR = "$dataRoot\dn3"
Start-Process python -ArgumentList "datanode\app.py" -WorkingDirectory $base -RedirectStandardOutput "$base\logs\dn3.log" -RedirectStandardError "$base\logs\dn3.err.log" -WindowStyle Hidden
$env:PORT = "5000"; $env:MASTER_DATA_DIR = "$dataRoot\master"; $env:DFSX_AUTO_REPAIR = "0"; $env:DATANODE_URLS = "http://127.0.0.1:5001,http://127.0.0.1:5002,http://127.0.0.1:5003"
Start-Process python -ArgumentList "master\app.py" -WorkingDirectory $base -RedirectStandardOutput "$base\logs\master.log" -RedirectStandardError "$base\logs\master.err.log" -WindowStyle Hidden
Write-Output "STARTED"
Start-Sleep -Seconds 3
Get-Process python | Select-Object Id, StartTime | Format-Table -AutoSize

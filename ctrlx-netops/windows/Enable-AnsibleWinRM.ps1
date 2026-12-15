#Requires -RunAsAdministrator
<#
  One-time setup on the Windows PC so Ansible can manage it over WinRM.
  Run in an elevated PowerShell:   .\Enable-AnsibleWinRM.ps1

  - creates a local admin user 'ansible' (you choose the password)
  - enables WinRM (HTTP 5985, NTLM; the session itself is encrypted by NTLM)
  - allows local admin accounts to use WinRM (needed on non-domain PCs)

  Undo later:
    Disable-PSRemoting -Force
    Stop-Service WinRM; Set-Service WinRM -StartupType Disabled
    Remove-LocalUser ansible
#>
param([string]$User = 'ansible')

$pw = Read-Host "Choose a password for local user '$User'" -AsSecureString
if (Get-LocalUser -Name $User -ErrorAction SilentlyContinue) {
    Set-LocalUser -Name $User -Password $pw
} else {
    New-LocalUser -Name $User -Password $pw -PasswordNeverExpires -Description 'Ansible demo' | Out-Null
}
# Administrators group by SID, so it also works on German/other-language Windows
Add-LocalGroupMember -SID 'S-1-5-32-544' -Member $User -ErrorAction SilentlyContinue

Enable-PSRemoting -Force -SkipNetworkProfileCheck
New-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' `
    -Name LocalAccountTokenFilterPolicy -Value 1 -PropertyType DWord -Force | Out-Null

Write-Host "`nWinRM listeners:" -ForegroundColor Cyan
winrm enumerate winrm/config/listener
Write-Host "`nThis PC's IPv4 addresses (put the LAN one in inventory.yml under eng_pc):" -ForegroundColor Cyan
Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -notlike '169.254.*' -and $_.IPAddress -ne '127.0.0.1' } |
    Format-Table InterfaceAlias, IPAddress -AutoSize

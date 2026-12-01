$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$rsa = [System.Security.Cryptography.RSACryptoServiceProvider]::new(3072)
$rsa.PersistKeyInCsp = $false
try {
  $key = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($rsa.ToXmlString($true)))
  $dlg = New-Object System.Windows.Forms.SaveFileDialog
  $dlg.Title = 'Save a PRIVATE signing key outside the GitHub repository'
  $dlg.FileName = 'TaskManager-release-private.txt'
  $dlg.Filter = 'Text file|*.txt'
  if ($dlg.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { exit 1 }
  [IO.File]::WriteAllText($dlg.FileName,$key)
  Set-Clipboard -Value $key
  [void][System.Windows.Forms.MessageBox]::Show('Key copied to clipboard. Paste into GitHub Actions secret RELEASE_SIGNING_KEY. Keep the saved file PRIVATE and outside the repository. Do not generate a new key for later releases.','Task Manager')
} finally { $rsa.Dispose() }

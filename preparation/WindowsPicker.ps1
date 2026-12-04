param([ValidateSet('file','folder')][string]$Kind)
$Initial = $env:VELDRA_PICKER_INITIAL
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class WindowsFolderPicker
{
    [ComImport, Guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")]
    private class FileOpenDialog { }

    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellItem
    {
        void BindToHandler(IntPtr context, ref Guid handler, ref Guid iid, out IntPtr result);
        void GetParent(out IShellItem parent);
        void GetDisplayName(uint type, out IntPtr name);
    }

    [ComImport, Guid("42F85136-DB7E-439C-85F1-E4075D135FC8"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr owner);
        void SetFileTypes(uint count, IntPtr types);
        void SetFileTypeIndex(uint index);
        void GetFileTypeIndex(out uint index);
        void Advise(IntPtr events, out uint cookie);
        void Unadvise(uint cookie);
        void SetOptions(uint options);
        void GetOptions(out uint options);
        void SetDefaultFolder(IShellItem folder);
        void SetFolder(IShellItem folder);
        void GetFolder(out IShellItem folder);
        void GetCurrentSelection(out IShellItem item);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetFileName(out IntPtr name);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string label);
        void GetResult(out IShellItem item);
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = true)]
    private static extern int SHCreateItemFromParsingName(string path, IntPtr context,
        ref Guid iid, out IShellItem item);

    public static string Choose(string initial, IntPtr owner)
    {
        var dialog = (IFileDialog)new FileOpenDialog();
        IShellItem folder = null, result = null;
        try
        {
            uint options;
            dialog.GetOptions(out options);
            dialog.SetOptions(options | 0x20 | 0x40 | 0x800); // folders, filesystem, existing paths
            dialog.SetTitle("Choisir un dossier");
            dialog.SetOkButtonLabel("Sélectionner ce dossier");
            Guid iid = typeof(IShellItem).GUID;
            if (!String.IsNullOrEmpty(initial) &&
                SHCreateItemFromParsingName(initial, IntPtr.Zero, ref iid, out folder) == 0)
                dialog.SetFolder(folder);
            int hr = dialog.Show(owner);
            if (hr == unchecked((int)0x800704C7)) return null;
            Marshal.ThrowExceptionForHR(hr);
            dialog.GetResult(out result);
            IntPtr name;
            result.GetDisplayName(0x80058000, out name); // filesystem path
            try { return Marshal.PtrToStringUni(name); }
            finally { Marshal.FreeCoTaskMem(name); }
        }
        finally
        {
            if (result != null) Marshal.ReleaseComObject(result);
            if (folder != null) Marshal.ReleaseComObject(folder);
            Marshal.ReleaseComObject(dialog);
        }
    }
}
'@

if ([IO.File]::Exists($Initial)) { $Initial = [IO.Path]::GetDirectoryName($Initial) }
if (![IO.Directory]::Exists($Initial)) { $Initial = '' }
$owner = New-Object System.Windows.Forms.Form
$owner.Text = 'Veldra Local'
$owner.ShowInTaskbar = $false
$owner.StartPosition = 'CenterScreen'
$owner.Size = New-Object System.Drawing.Size(1,1)
$owner.Opacity = 0
$owner.TopMost = $true
try {
    $owner.Show()
    $owner.Activate()
    $chosen = $null
    if ($Kind -eq 'folder') {
        $chosen = [WindowsFolderPicker]::Choose($Initial, $owner.Handle)
    } else {
        $dialog = New-Object System.Windows.Forms.OpenFileDialog
        try {
            $dialog.Title = 'Choisir un fichier'
            $dialog.InitialDirectory = $Initial
            $dialog.CheckFileExists = $true
            $dialog.Multiselect = $false
            $dialog.Filter = 'Tous les fichiers (*.*)|*.*'
            if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
                $chosen = $dialog.FileName
            }
        } finally { $dialog.Dispose() }
    }
    if ($chosen) { [Console]::WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($chosen))) }
} finally { $owner.Dispose() }

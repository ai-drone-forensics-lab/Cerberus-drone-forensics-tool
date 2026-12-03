using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;

namespace Cerberus.Desktop.Services;

// One Shell browser: navigate with Open, or accept the highlighted file/folder.
// COM callback interfaces and their containing type must be public for QueryInterface.
public static class EvidencePathDialog
{
    private const uint SelectControl = 1001;
    private const uint CurrentFolderControl = 1002;
    private const int Cancelled = unchecked((int)0x800704C7);

    public static string? Show(Window owner, string title)
    {
        var dialog = (IFileDialog)new FileOpenDialog();
        uint cookie = 0;
        try
        {
            dialog.SetOptions(0x8 | 0x40 | 0x800 | 0x1000 | 0x2000000); // Keep working directory, existing filesystem items, no recent-history entry.
            dialog.SetTitle(title);
            dialog.SetOkButtonLabel("열기");
            dialog.SetFileNameLabel("파일 이름");
            ((IFileDialogCustomize)dialog).AddPushButton(SelectControl, "선택 항목 등록");
            ((IFileDialogCustomize)dialog).AddPushButton(CurrentFolderControl, "현재 폴더 등록");
            var events = new SelectionEvents(dialog);
            dialog.Advise(events, out cookie);
            var result = dialog.Show(new WindowInteropHelper(owner).EnsureHandle());
            if (result == Cancelled) return null;
            Marshal.ThrowExceptionForHR(result);
            if (events.Selection is not null) return events.Selection;
            dialog.GetResult(out var item);
            return ExistingPath(item);
        }
        finally
        {
            if (cookie != 0) dialog.Unadvise(cookie);
            Marshal.ReleaseComObject(dialog);
        }
    }

    private static string? ExistingPath(IShellItem item)
    {
        try
        {
            item.GetDisplayName(0x80058000, out var memory); // SIGDN_FILESYSPATH
            try
            {
                var path = Marshal.PtrToStringUni(memory);
                return path is not null && (File.Exists(path) || Directory.Exists(path)) ? path : null;
            }
            finally { Marshal.FreeCoTaskMem(memory); }
        }
        finally { Marshal.ReleaseComObject(item); }
    }

    [ComVisible(true), ClassInterface(ClassInterfaceType.None)]
    private sealed class SelectionEvents(IFileDialog dialog) : IFileDialogEvents, IFileDialogControlEvents
    {
        public string? Selection { get; private set; }
        public int OnButtonClicked(IFileDialogCustomize customize, uint control)
        {
            if (control != SelectControl && control != CurrentFolderControl) return 0;
            try
            {
                IShellItem item;
                if (control == CurrentFolderControl) dialog.GetFolder(out item);
                else
                {
                    try { dialog.GetCurrentSelection(out item); }
                    catch (COMException) { dialog.GetFolder(out item); }
                }
                if (ExistingPath(item) is { } path) { Selection = path; dialog.Close(0); }
                else MessageBox.Show("실제 파일이나 폴더를 선택하세요. 폴더 안에 들어왔다면 ‘현재 폴더 등록’을 누르세요.", "증거 선택", MessageBoxButton.OK, MessageBoxImage.Information);
            }
            catch (COMException) { MessageBox.Show("선택한 경로를 읽지 못했습니다. 폴더에 접근할 수 있는지 확인한 뒤 다시 선택하세요.", "증거 선택", MessageBoxButton.OK, MessageBoxImage.Information); }
            return 0;
        }
        public int OnFileOk(IFileDialog sender) => 0;
        public int OnFolderChanging(IFileDialog sender, IShellItem folder) => 0;
        public int OnFolderChange(IFileDialog sender) => 0;
        public int OnSelectionChange(IFileDialog sender) => 0;
        public int OnShareViolation(IFileDialog sender, IShellItem item, out uint response) { response = 0; return 0; }
        public int OnTypeChange(IFileDialog sender) => 0;
        public int OnOverwrite(IFileDialog sender, IShellItem item, out uint response) { response = 0; return 0; }
        public int OnItemSelected(IFileDialogCustomize customize, uint control, uint item) => 0;
        public int OnCheckButtonToggled(IFileDialogCustomize customize, uint control, bool value) => 0;
        public int OnControlActivating(IFileDialogCustomize customize, uint control) => 0;
    }

    [ComImport, Guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7"), ClassInterface(ClassInterfaceType.None)]
    private class FileOpenDialog { }

    // Methods retain the native vtable order, including unused slots.
    [ComImport, Guid("42F85136-DB7E-439C-85F1-E4075D135FC8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr owner);
        void SetFileTypes(uint count, IntPtr filters);
        void SetFileTypeIndex(uint index);
        void GetFileTypeIndex(out uint index);
        void Advise(IFileDialogEvents events, out uint cookie);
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
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string label);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string label);
        void GetResult(out IShellItem item);
        void AddPlace(IShellItem item, uint alignment);
        void SetDefaultExtension([MarshalAs(UnmanagedType.LPWStr)] string extension);
        void Close(int result);
        void SetClientGuid(ref Guid guid);
        void ClearClientData();
        void SetFilter(IntPtr filter);
    }

    [ComImport, Guid("E6FDD21A-163F-4975-9C8C-A69F1BA37034"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IFileDialogCustomize
    {
        void EnableOpenDropDown(uint control);
        void AddMenu(uint control, [MarshalAs(UnmanagedType.LPWStr)] string label);
        void AddPushButton(uint control, [MarshalAs(UnmanagedType.LPWStr)] string label);
    }

    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IShellItem
    {
        void BindToHandler(IntPtr context, ref Guid handler, ref Guid iid, out IntPtr result);
        void GetParent(out IShellItem parent);
        void GetDisplayName(uint kind, out IntPtr name);
        void GetAttributes(uint mask, out uint attributes);
        void Compare(IShellItem other, uint hint, out int order);
    }

    [ComVisible(true), Guid("973510DB-7D7F-452B-8975-74A85828D354"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IFileDialogEvents
    {
        [PreserveSig] int OnFileOk(IFileDialog dialog);
        [PreserveSig] int OnFolderChanging(IFileDialog dialog, IShellItem folder);
        [PreserveSig] int OnFolderChange(IFileDialog dialog);
        [PreserveSig] int OnSelectionChange(IFileDialog dialog);
        [PreserveSig] int OnShareViolation(IFileDialog dialog, IShellItem item, out uint response);
        [PreserveSig] int OnTypeChange(IFileDialog dialog);
        [PreserveSig] int OnOverwrite(IFileDialog dialog, IShellItem item, out uint response);
    }

    [ComVisible(true), Guid("36116642-D713-4B97-9B83-7484A9D00433"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IFileDialogControlEvents
    {
        [PreserveSig] int OnItemSelected(IFileDialogCustomize customize, uint control, uint item);
        [PreserveSig] int OnButtonClicked(IFileDialogCustomize customize, uint control);
        [PreserveSig] int OnCheckButtonToggled(IFileDialogCustomize customize, uint control, [MarshalAs(UnmanagedType.Bool)] bool value);
        [PreserveSig] int OnControlActivating(IFileDialogCustomize customize, uint control);
    }
}

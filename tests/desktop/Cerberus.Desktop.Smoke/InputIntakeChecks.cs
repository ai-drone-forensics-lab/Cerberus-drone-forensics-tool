using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Cerberus.Desktop.Services;
using Cerberus.Desktop.ViewModels;
using Cerberus.EngineClient;

internal static partial class Program
{
    private static void VerifyInputIntake()
    {
        var root = Path.Combine(Path.GetTempPath(), "cerberus-input-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try
        {
            var dialogs = new FakeDialogs();
            var vm = new EvidenceIntakeViewModel(dialogs);
            foreach (var name in new[] { "한글 증거.zip", "data.tar", "data.tar.gz", "sd.img", "decrypted.bin" })
            {
                var path = Path.Combine(root, name); File.WriteAllText(path, "picker fixture");
                dialogs.EvidenceFile = path; vm.PickSourceFile.Execute(vm.Sources[0]);
                dialogs.EvidenceFile = null; vm.PickSourceFile.Execute(vm.Sources[0]);
                Check(vm.Sources[0].Path == path && vm.Sources[0].DisplayName == name, "File selection and cancellation retain the actual file path");
            }
            vm.SelectManufacturer.Execute(vm.Manufacturers.Single(m => m.Name == "Potensic"));
            Check(!vm.IsAtom, "SD remains hidden before model selection");
            vm.SelectedModel = "ATOM 2";
            Check(vm.IsAtom && !vm.IsDji, "Only Atom2 exposes SD");
            var sd = Path.Combine(root, "sd.img");
            dialogs.EvidenceFile = sd; vm.PickSourceFile.Execute(vm.AtomSd);
            var combined = new EvidenceIntakeSelection("Potensic", "ATOM 2", new Dictionary<string,string> { ["aircraft"] = vm.Sources[0].Path! }, [], root, AtomSdPath: sd);
            Check(combined.SourcePaths.Count == 2 && combined.AdditionalInputs.Single() is { Key: "aircraft-sd", Role: "aircraft", AcquisitionSource: "SD card" }, "SD has an independent root key and the existing aircraft role");
            Check(EvidenceFileInventory.Count(combined).All(c => c.Count == 1 && c.Complete), "Single-file evidence counts do not masquerade as empty folders");
            var workspace = new EvidenceWorkspace(); workspace.Configure(false, combined);
            Check(workspace.Roots.Count == 2 && workspace.Find("aircraft-sd/sd.img") is { IsDirectory: false, FullPath: not null }, "File roots remain real files and keep distinct SD navigation");
            vm.RemoveSource.Execute(vm.Sources[0]);
            vm.Next.Execute(null); vm.Next.Execute(null);
            Check(vm.Step == 2, "SD-only evidence can advance without an artificial main-input requirement");
            vm.WorkspacePath = Directory.CreateDirectory(Path.Combine(root, "output")).FullName; vm.Next.Execute(null);
            Check(vm.PreparedSelection?.AdditionalInputs.Single().Path == sd, "SD-only case start retains its file path");
            vm.SelectedModel = "기종 선택";
            Check(!vm.IsAtom && !vm.AtomSd.HasPath, "Changing model clears hidden SD");
            vm.SelectedModel = "ATOM 2"; vm.AtomSd.Path = sd;
            vm.SelectManufacturer.Execute(vm.Manufacturers.Single(m => m.Name == "DJI")); vm.SelectedModel = "Neo";
            Check(vm.IsDji && !vm.IsAtom && !vm.AtomSd.HasPath, "DJI keeps its FlightRecord condition and never inherits SD");
            var legacy = new EvidenceIntakeSelection("HOVERAir", "X1 Pro", new Dictionary<string,string>(), [], root, AtomSdPath: sd);
            Check(legacy.AdditionalInputs.Count == 0 && legacy.SourcePaths.Count == 0, "Non-Atom snapshots cannot serialize hidden SD");
            var json = JsonSerializer.Serialize(new DesktopRunRequest("Potensic", "ATOM 2", combined.SourceFolders, [], root, AdditionalInputs: combined.AdditionalInputs), DesktopEngineClient.Json);
            Check(JsonDocument.Parse(json).RootElement.GetProperty("additionalInputs")[0].GetProperty("role").GetString() == "aircraft", "Private request preserves aircraft role without creating an sd platform");
            var app = new Cerberus.Desktop.App(); app.InitializeComponent(); app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
            var shell = new Cerberus.Desktop.MainWindow();
            var intake = new EvidenceIntakeViewModel(dialogs);shell.DataContext=intake;
            intake.SelectManufacturer.Execute(intake.Manufacturers.Single(m => m.Name == "Potensic")); intake.SelectedModel = "ATOM 2"; intake.Next.Execute(null); intake.AtomSd.Path = sd;
            shell.ShowActivated = false; shell.Show();
            shell.Dispatcher.Invoke(() => { }, System.Windows.Threading.DispatcherPriority.ContextIdle);
            shell.Measure(new Size(1280,800)); shell.Arrange(new Rect(0,0,1280,800)); shell.UpdateLayout();
            IEnumerable<DependencyObject> Visuals(DependencyObject parent)
            {
                for(var i=0;i<VisualTreeHelper.GetChildrenCount(parent);i++)
                {var child=VisualTreeHelper.GetChild(parent,i);yield return child;foreach(var nested in Visuals(child))yield return nested;}
            }
            var ordinaryFolder=Directory.CreateDirectory(Path.Combine(root,"일반 폴더")).FullName;
            dialogs.EvidenceFile=null;
            foreach(var source in intake.Sources)
            {
                var buttons=Visuals(shell).OfType<Button>().Where(b=>ReferenceEquals(b.DataContext,source)).ToArray();
                var folderButton=buttons.Single(b=>ReferenceEquals(b.Command,intake.PickEvidence));
                string Caption() { shell.Dispatcher.Invoke(() => { }, System.Windows.Threading.DispatcherPriority.DataBind); return ((TextBlock)folderButton.Content).Text; }
                dialogs.Folder=ordinaryFolder;folderButton.Command.Execute(folderButton.CommandParameter);
                Check(source.Path==ordinaryFolder&&Caption()==Path.GetFileName(ordinaryFolder)&&Convert.ToString(folderButton.ToolTip)==ordinaryFolder,"Unified evidence button displays the selected folder name and path: "+source.Key);
                dialogs.Folder=null;folderButton.Command.Execute(folderButton.CommandParameter);
                Check(source.Path==ordinaryFolder,"Folder picker cancellation preserves the path: "+source.Key);
                foreach(var extension in new[]{"zip","tar","tar.gz","img"})
                {
                    dialogs.EvidenceFile=Path.Combine(root,"입력."+extension);File.WriteAllText(dialogs.EvidenceFile,"picker fixture");
                    folderButton.Command.Execute(folderButton.CommandParameter);
                    Check(source.Path==dialogs.EvidenceFile&&Caption()==Path.GetFileName(dialogs.EvidenceFile),"Unified picker displays the selected evidence file: "+source.Key+" "+extension);
                }
                dialogs.EvidenceFile=null;
                dialogs.Folder=ordinaryFolder;folderButton.Command.Execute(folderButton.CommandParameter);
                Check(source.Path==ordinaryFolder,"A file selection can be replaced directly with an ordinary folder: "+source.Key);
            }
            shell.UpdateLayout();
            Check(((FrameworkElement)shell.FindName("AtomSdPanel")).Visibility == Visibility.Visible, "Atom SD is visible in the actual WPF intake");
            var surface = (FrameworkElement)shell.Content;
            var bitmap = new RenderTargetBitmap((int)surface.ActualWidth,(int)surface.ActualHeight,96,96,PixelFormats.Pbgra32); bitmap.Render(surface);
            var encoder = new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(bitmap));
            Directory.CreateDirectory(".local/input-ui-20261201"); using(var stream=File.Create(".local/input-ui-20261201/atom-inputs.png")) encoder.Save(stream);
            var longName=new string('f',100);Directory.CreateDirectory(Path.Combine(root,longName));
            var treeWorkspace=new EvidenceWorkspace();treeWorkspace.Configure(false,new("HOVERAir","X1 Pro",new Dictionary<string,string>{{"aircraft",root}},[],root+"-output"));
            var files=new Cerberus.Desktop.Views.FilesView(treeWorkspace);var treeHost=new Window{Content=files,Width=1000,Height=700};treeHost.Show();
            var tree=(TreeView)files.FindName("Tree");treeHost.UpdateLayout();
            var treeRoot=(TreeViewItem)tree.ItemContainerGenerator.ContainerFromIndex(0);treeRoot.IsExpanded=true;treeHost.UpdateLayout();
            shell.Dispatcher.Invoke(()=>{},System.Windows.Threading.DispatcherPriority.ContextIdle);
            var longNode=treeWorkspace.Roots[0].Children.Single(n=>n.Name==longName);
            var longItem=(TreeViewItem)treeRoot.ItemContainerGenerator.ContainerFromItem(longNode);longItem.IsExpanded=true;treeHost.UpdateLayout();
            var treeScroll=Visuals(tree).OfType<ScrollViewer>().First();treeScroll.ScrollToHorizontalOffset(0);treeHost.UpdateLayout();
            Check(treeScroll.ExtentWidth>treeScroll.ViewportWidth,"Long tree-label fixture requires horizontal scrolling");
            longItem.BringIntoView();treeHost.UpdateLayout();shell.Dispatcher.Invoke(()=>{},System.Windows.Threading.DispatcherPriority.ContextIdle);
            Check(treeScroll.HorizontalOffset==0,"Expanding and bringing a long folder into view preserves horizontal tree position");treeHost.Close();
            shell.Close(); app.Shutdown();
            Console.WriteLine("Input file/SD checks passed.");
        }
        finally { Directory.Delete(root, true); }
    }
}

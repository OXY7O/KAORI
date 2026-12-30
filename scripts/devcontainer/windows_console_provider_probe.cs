// Read-only, one-shot Windows service identity qualification for KAORI.
// No guest operation, credentials, trust, service installation or network listener.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.ServiceProcess;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

internal sealed class ConsoleProviderProbe : ServiceBase
{
    internal const string Name = "KAORIConsoleProviderProbe";
    private static readonly string Sdk = @"C:\Program Files (x86)\VMware\VMware VIX\Workstation-17.0.0\64bit\vix.dll";
    private static readonly string Vmrun = @"C:\Program Files (x86)\VMware\VMware Workstation\vmrun.exe";
    private static readonly string[] Exports = {
        "VixHost_Connect", "VixHost_OpenVM", "VixVM_LoginInGuest",
        "VixVM_GetFileInfoInGuest", "VixVM_CopyFileFromGuestToHost",
        "VixVM_LogoutFromGuest", "VixJob_CheckCompletion", "VixJob_Wait",
        "Vix_GetProperties", "Vix_FreeBuffer", "Vix_ReleaseHandle", "VixHost_Disconnect"
    };

    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    private static extern IntPtr LoadLibraryEx(string path, IntPtr file, uint flags);
    [DllImport("kernel32.dll", CharSet=CharSet.Ansi, ExactSpelling=true)]
    private static extern IntPtr GetProcAddress(IntPtr module, string name);
    [DllImport("kernel32.dll")]
    private static extern bool FreeLibrary(IntPtr module);

    private static string Digest(byte[] raw)
    {
        using (var h=SHA256.Create())
            return BitConverter.ToString(h.ComputeHash(raw)).Replace("-","").ToLowerInvariant();
    }
    private static string FileDigest(string path, long max)
    {
        var info = new FileInfo(path);
        if (!info.Exists || info.Length <= 0 || info.Length > max ||
           (info.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new InvalidOperationException();
        using (var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
        using (var hash = SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(file)).Replace("-","").ToLowerInvariant();
    }

    private static int SdkExports()
    {
        if (!Environment.Is64BitProcess || !File.Exists(Sdk)) return 0;
        IntPtr module = LoadLibraryEx(Sdk, IntPtr.Zero, 0x1100);
        if (module == IntPtr.Zero) return 0;
        try { return Exports.Count(x => GetProcAddress(module,x) != IntPtr.Zero); }
        finally { FreeLibrary(module); }
    }

    // Native Workstation host inventory only. No guest arguments.
    private static List<string> Inventory(out int count, out string status)
    {
        count = -1; status = "UNAVAILABLE";
        var pins = new List<string>();
        if (!File.Exists(Vmrun)) return pins;
        using (var p = new Process()) {
            p.StartInfo = new ProcessStartInfo {
                FileName = Vmrun, Arguments = "-T ws list",
                UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true, RedirectStandardError = true,
                WorkingDirectory = Path.GetDirectoryName(Vmrun)
            };
            if (!p.Start()) return pins;
            var stdout = p.StandardOutput.ReadToEndAsync();
            var stderr = p.StandardError.ReadToEndAsync();
            try {
                if (!p.WaitForExit(15000)) { p.Kill(); p.WaitForExit(3000); status="TIMEOUT"; return pins; }
                if (!Task.WaitAll(new Task[]{stdout, stderr}, 2000) ||
                    p.ExitCode != 0 || stdout.Result.Length > 16384) return pins;
                string[] lines = stdout.Result.Replace("\r","").Split(new[]{'\n'}, StringSplitOptions.RemoveEmptyEntries);
                if (lines.Length == 0 || !lines[0].StartsWith("Total running VMs: ", StringComparison.Ordinal)) return pins;
                int n;
                if (!Int32.TryParse(lines[0].Substring(19), out n) || n < 0 || n > 32 || lines.Length != n+1) return pins;
                count=n;
                foreach (string line in lines.Skip(1)) {
                    try {
                        var path=Path.GetFullPath(line.Trim());
                        if (!path.EndsWith(".vmx", StringComparison.OrdinalIgnoreCase)) continue;
                        string hash=FileDigest(path, 2*1024*1024);
                        pins.Add(Digest(Encoding.UTF8.GetBytes(path.ToUpperInvariant()+"\n"+hash)));
                    } catch { /* Only report count. No path or error detail. */ }
                }
                pins.Sort(StringComparer.Ordinal);
                status="OBSERVED";
                return pins;
            } finally {
                if (!p.HasExited) { try { p.Kill(); p.WaitForExit(3000); } catch {} }
            }
        }
    }

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate int Connect(int version,int provider,IntPtr host,int port,IntPtr user,IntPtr password,int options,int props,IntPtr cb,IntPtr data);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate int Open(int host,IntPtr path,int options,int props,IntPtr cb,IntPtr data);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate ulong Completed(int job,out byte done);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate ulong WaitHandle(int job,int property,out int handle,int none);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate ulong GetPath(int vm,int property,out IntPtr path,int none);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate ulong GetState(int vm,int p1,out int power,int p2,out int tools,int none);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate void Free(IntPtr ptr);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate void Release(int handle);
    private static T Func<T>(IntPtr library,string name) where T:class
    {
        var ptr=GetProcAddress(library,name);
        if(ptr==IntPtr.Zero)throw new InvalidOperationException();
        return Marshal.GetDelegateForFunctionPointer(ptr,typeof(T)) as T;
    }
    private static int AwaitHandle(IntPtr library,int job,Stopwatch timer)
    {
        if(job==0)throw new InvalidOperationException();
        var complete=Func<Completed>(library,"VixJob_CheckCompletion");
        var wait=Func<WaitHandle>(library,"VixJob_Wait");
        var release=Func<Release>(library,"Vix_ReleaseHandle");
        try {
            while(timer.ElapsedMilliseconds<26000) {
                byte done;
                if(complete(job,out done)!=0)throw new InvalidOperationException();
                if(done==1) {
                    int h;
                    if(wait(job,3010,out h,0)!=0 || h==0)throw new InvalidOperationException();
                    return h;
                }
                if(done!=0)throw new InvalidOperationException();
                Thread.Sleep(25);
            }
            throw new System.TimeoutException();
        } finally { release(job); }
    }
    // Probe only the three explicitly pinned local VMX assets. Do not log in,
    // run a guest command, modify power state, or transfer any guest file.
    private static string DirectAssets(bool service)
    {
        if(!service)return "DIRECT_ASSET_READABLE=NOT_REQUESTED\nDIRECT_ASSET_OPEN=NOT_REQUESTED\nDIRECT_ASSET_READY=NOT_REQUESTED\n";
        int opened=0,ready=0,readable=0;
        IntPtr lib=IntPtr.Zero;
        int host=0;
        try {
            var manifest=Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"assets.txt");
            var rows=File.ReadAllLines(manifest,Encoding.UTF8);
            if(rows.Length!=3)throw new InvalidOperationException();
            var seen=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var targets=new List<string>();
            foreach(var row in rows) {
                var parts=row.Split('\t');
                if(parts.Length!=2 || parts[0].Length!=64)throw new InvalidOperationException();
                var path=Path.GetFullPath(parts[1]);
                if(!path.EndsWith(".vmx",StringComparison.OrdinalIgnoreCase)||!seen.Add(path))throw new InvalidOperationException();
                try {
                    if(FileDigest(path,2*1024*1024)!=parts[0])continue;
                    readable++; targets.Add(path);
                }catch{}
            }
            lib=LoadLibraryEx(Sdk,IntPtr.Zero,0x1100);
            if(lib==IntPtr.Zero)throw new InvalidOperationException();
            var timer=Stopwatch.StartNew();
            var connect=Func<Connect>(lib,"VixHost_Connect");
            var open=Func<Open>(lib,"VixHost_OpenVM");
            var getPath=Func<GetPath>(lib,"Vix_GetProperties");
            var getState=Func<GetState>(lib,"Vix_GetProperties");
            var free=Func<Free>(lib,"Vix_FreeBuffer");
            var release=Func<Release>(lib,"Vix_ReleaseHandle");
            host=AwaitHandle(lib,connect(-1,3,IntPtr.Zero,0,IntPtr.Zero,IntPtr.Zero,0,0,IntPtr.Zero,IntPtr.Zero),timer);
            foreach(var path in targets) {
                int vm=0;
                var encoded=Encoding.UTF8.GetBytes(path+"\0");
                var ptr=Marshal.AllocHGlobal(encoded.Length);
                try {
                    Marshal.Copy(encoded,0,ptr,encoded.Length);
                    vm=AwaitHandle(lib,open(host,ptr,0,0,IntPtr.Zero,IntPtr.Zero),timer);
                    IntPtr actual;
                    if(getPath(vm,103,out actual,0)!=0||actual==IntPtr.Zero)continue;
                    try {
                        // Windows Workstation paths from VIX are UTF-8.
                        int bytes=0;
                        while(bytes<32768 && Marshal.ReadByte(actual,bytes)!=0)bytes++;
                        if(bytes==32768)continue;
                        var buffer=new byte[bytes]; Marshal.Copy(actual,buffer,0,bytes);
                        if(!String.Equals(Encoding.UTF8.GetString(buffer),path,StringComparison.OrdinalIgnoreCase))continue;
                        opened++;
                        int power,tools;
                        if(getState(vm,129,out power,152,out tools,0)==0 && (power==8||power==72) && tools==2)ready++;
                    }finally { free(actual); }
                }catch{}finally { if(vm!=0)release(vm); Marshal.FreeHGlobal(ptr); }
            }
        }catch{}finally {
            if(lib!=IntPtr.Zero) {
                try { if(host!=0)Func<Release>(lib,"VixHost_Disconnect")(host); }catch{}
                FreeLibrary(lib);
            }
        }
        return "DIRECT_ASSET_READABLE="+readable+"/3\nDIRECT_ASSET_OPEN="+opened+"/3\nDIRECT_ASSET_READY="+ready+"/3\n";
    }

    private static string Readback(bool service)
    {
        var identity=WindowsIdentity.GetCurrent();
        var sid=identity.User;
        var principal=new WindowsPrincipal(identity);
        bool own=false;
        if (service) {
            var expected=(SecurityIdentifier)new NTAccount("NT SERVICE",Name).Translate(typeof(SecurityIdentifier));
            own=sid.Equals(expected);
        }
        bool isAdmin=principal.IsInRole(WindowsBuiltInRole.Administrator);
        int sdk=SdkExports();
        int count; string status;
        var pins=Inventory(out count,out status);
        return String.Join("\n",new[]{
            "SCHEMA=KAORI_CONSOLE_PROVIDER_PROBE_V1",
            "MODE="+(service?"SERVICE":"INTERACTIVE"),
            "SERVICE_IDENTITY_MATCH="+(own?"TRUE":"FALSE"),
            "ADMINISTRATOR="+(isAdmin?"TRUE":"FALSE"),
            "SDK_EXPORTS="+sdk.ToString()+"/12",
            "INVENTORY_STATUS="+status,
            "RUNNING_VM_COUNT="+count.ToString(),
            "READABLE_VMX_COUNT="+pins.Count.ToString(),
            "INVENTORY_REF="+Digest(Encoding.ASCII.GetBytes(String.Join("\n",pins))),
            "GUEST_ACCESS=NONE",
        })+"\n"+DirectAssets(service);
    }

    private ConsoleProviderProbe() { ServiceName=Name; AutoLog=false; CanStop=true; }
    protected override void OnStart(string[] args)
    {
        if (args.Length!=0) throw new InvalidOperationException();
        var thread=new Thread(()=> {
            try {
                var raw=Readback(true);
                var outPath=Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"output","result.txt");
                using (var file=new FileStream(outPath,FileMode.CreateNew,FileAccess.Write,FileShare.Read))
                using (var writer=new StreamWriter(file,new UTF8Encoding(false))) { writer.Write(raw); writer.Flush(); file.Flush(true); }
            } catch { /* Sanitized missing output is held by bootstrap. */ }
            finally { Stop(); }
        });
        thread.IsBackground=true;
        thread.Start();
    }
    protected override void OnStop() {}
    private static int Main(string[] args)
    {
        if (args.Length==1 && args[0]=="--interactive-check") {
            try { Console.Write(Readback(false)); return 0; } catch { Console.WriteLine("PROBE=REFUSED"); return 1; }
        }
        if (args.Length!=0) return 2;
        ServiceBase.Run(new ConsoleProviderProbe());
        return 0;
    }
}

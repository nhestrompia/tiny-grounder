// wasapi-helper: Windows communications-mode capture for grounder-voice spoken replies (echo-cancelled mic + our own
// playback), the Windows counterpart of planner/speech/vpio_helper.
//
//   wasapi-helper.exe            (no arguments)
//
// stdin:  16 kHz mono s16le, the reply audio to play, in any chunk size (silence when nothing is playing is fine)
// stdout: 16 kHz mono s16le, the microphone, in 10 ms frames (160 samples)
// stderr: one JSON line {"ev":"ready",...} when running, or {"ev":"error","msg":...}; later lines are notices
//
// Both streams are shared-mode WASAPI on the default *communications* endpoints, tagged AudioCategory_Communications,
// so Windows runs its communications-mode effects on the capture: the driver's or Windows' own acoustic echo canceller
// (Voice Clarity on Windows 11) when the endpoint has one. IAcousticEchoCancellationControl (Windows 11 22H2+, build
// 22621) points that canceller at the render endpoint our reply plays on; IAudioEffectsManager (same builds) tells us
// whether an AEC effect is actually on. The ready line says so: "aec":"system" (an AEC effect is on) or "none" (not,
// or Windows can't tell us): grounder-voice then runs WebRTC AEC3 and its echo gate on this capture itself.
//
// Build: build.ps1 (the .NET Framework's csc.exe that ships with Windows; nothing to install). Nothing is written
// to disk. Format conversion to and from the device's mix format is WASAPI's (AUTOCONVERTPCM).
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

static class Native
{
    public const int CLSCTX_ALL = 23;
    public const uint AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000;
    public const uint AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000;
    public const uint AUDCLNT_BUFFERFLAGS_SILENT = 0x2;
    public const int AudioCategory_Communications = 3;
    public const int eRender = 0, eCapture = 1, eCommunications = 2;
    public static Guid CLSID_MMDeviceEnumerator = new Guid("BCDE0395-E52F-467C-8E3D-C4579291692E");
    public static Guid IID_IAudioClient2 = new Guid("726778CD-F60A-4EDA-82DE-E47610CD78AA");
    public static Guid IID_IAudioCaptureClient = new Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317");
    public static Guid IID_IAudioRenderClient = new Guid("F294ACFC-3146-4483-A7BF-ADDCA7C260E2");
    public static Guid IID_IAcousticEchoCancellationControl = new Guid("f4ae25b5-aaa3-437d-b6b3-dbbe2d0e9549");
    public static Guid IID_IAudioEffectsManager = new Guid("4460B3AE-4B44-4527-8676-7548A8ACD260");
    public static Guid AUDIO_EFFECT_TYPE_ACOUSTIC_ECHO_CANCELLATION = new Guid("6f64adbe-8211-11e2-8c70-2c27d7f001fa");
}

[StructLayout(LayoutKind.Sequential, Pack = 2)]
struct WaveFormatEx
{
    public ushort wFormatTag, nChannels;
    public uint nSamplesPerSec, nAvgBytesPerSec;
    public ushort nBlockAlign, wBitsPerSample, cbSize;
}

[StructLayout(LayoutKind.Sequential)]
struct AudioClientProperties
{
    public uint cbSize;
    public int bIsOffload;
    public int eCategory;
    public int Options;
}

[StructLayout(LayoutKind.Sequential)]
struct AudioEffect
{
    public Guid id;
    public int canSetState;
    public int state;  // AUDIO_EFFECT_STATE_OFF = 0, ON = 1
}

[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator
{
    [PreserveSig] int EnumAudioEndpoints(int dataFlow, int stateMask, out IntPtr devices);
    [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice device);
}

[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice
{
    [PreserveSig] int Activate(ref Guid iid, int clsCtx, IntPtr activationParams, [MarshalAs(UnmanagedType.IUnknown)] out object iface);
    [PreserveSig] int OpenPropertyStore(int access, out IntPtr store);
    [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
    [PreserveSig] int GetState(out int state);
}

[ComImport, Guid("726778CD-F60A-4EDA-82DE-E47610CD78AA"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioClient2
{
    // IAudioClient
    [PreserveSig] int Initialize(int shareMode, uint streamFlags, long bufferDuration, long periodicity, IntPtr format, IntPtr sessionGuid);
    [PreserveSig] int GetBufferSize(out uint frames);
    [PreserveSig] int GetStreamLatency(out long latency);
    [PreserveSig] int GetCurrentPadding(out uint frames);
    [PreserveSig] int IsFormatSupported(int shareMode, IntPtr format, out IntPtr closest);
    [PreserveSig] int GetMixFormat(out IntPtr format);
    [PreserveSig] int GetDevicePeriod(out long defaultPeriod, out long minimumPeriod);
    [PreserveSig] int Start();
    [PreserveSig] int Stop();
    [PreserveSig] int Reset();
    [PreserveSig] int SetEventHandle(IntPtr handle);
    [PreserveSig] int GetService(ref Guid iid, [MarshalAs(UnmanagedType.IUnknown)] out object service);
    // IAudioClient2
    [PreserveSig] int IsOffloadCapable(int category, out int capable);
    [PreserveSig] int SetClientProperties(ref AudioClientProperties props);
    [PreserveSig] int GetBufferSizeLimits(IntPtr format, int eventDriven, out long min, out long max);
}

[ComImport, Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioCaptureClient
{
    [PreserveSig] int GetBuffer(out IntPtr data, out uint frames, out uint flags, out ulong devicePosition, out ulong qpcPosition);
    [PreserveSig] int ReleaseBuffer(uint frames);
    [PreserveSig] int GetNextPacketSize(out uint frames);
}

[ComImport, Guid("F294ACFC-3146-4483-A7BF-ADDCA7C260E2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioRenderClient
{
    [PreserveSig] int GetBuffer(uint frames, out IntPtr data);
    [PreserveSig] int ReleaseBuffer(uint frames, uint flags);
}

[ComImport, Guid("f4ae25b5-aaa3-437d-b6b3-dbbe2d0e9549"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAcousticEchoCancellationControl
{
    [PreserveSig] int SetEchoCancellationRenderEndpoint([MarshalAs(UnmanagedType.LPWStr)] string endpointId);
}

[ComImport, Guid("4460B3AE-4B44-4527-8676-7548A8ACD260"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEffectsManager
{
    [PreserveSig] int RegisterAudioEffectsChangedNotificationCallback(IntPtr client);
    [PreserveSig] int UnregisterAudioEffectsChangedNotificationCallback(IntPtr client);
    [PreserveSig] int GetAudioEffects(out IntPtr effects, out uint count);
    [PreserveSig] int SetAudioEffectState(Guid effectId, int state);
}

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
class MMDeviceEnumeratorCom { }

static class Program
{
    const int Rate = 16000, Tick = 160;
    static readonly object ErrLock = new object();
    static Stream stderr = Console.OpenStandardError();

    static void Emit(string json)
    {
        lock (ErrLock)
        {
            byte[] b = Encoding.UTF8.GetBytes(json + "\n");
            stderr.Write(b, 0, b.Length);
            stderr.Flush();
        }
    }

    static string Esc(string s) { return (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\""); }

    static int Fail(string msg)
    {
        Emit("{\"ev\":\"error\",\"msg\":\"" + Esc(msg) + "\"}");
        return 1;
    }

    static void Check(int hr, string what)
    {
        if (hr < 0) throw new Exception(what + " failed: 0x" + hr.ToString("X8"));
    }

    static IAudioClient2 Open(IMMDevice dev, string what)
    {
        object o;
        Guid iid = Native.IID_IAudioClient2;
        Check(dev.Activate(ref iid, Native.CLSCTX_ALL, IntPtr.Zero, out o), what + " Activate(IAudioClient2)");
        IAudioClient2 client = (IAudioClient2)o;
        AudioClientProperties p = new AudioClientProperties();
        p.cbSize = (uint)Marshal.SizeOf(typeof(AudioClientProperties));
        p.eCategory = Native.AudioCategory_Communications;
        Check(client.SetClientProperties(ref p), what + " SetClientProperties(Communications)");
        WaveFormatEx f = new WaveFormatEx();
        f.wFormatTag = 1; f.nChannels = 1; f.nSamplesPerSec = Rate; f.wBitsPerSample = 16; f.nBlockAlign = 2;
        f.nAvgBytesPerSec = Rate * 2; f.cbSize = 0;
        IntPtr pf = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(WaveFormatEx)));
        try
        {
            Marshal.StructureToPtr(f, pf, false);
            uint flags = Native.AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | Native.AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY;
            Check(client.Initialize(0, flags, 1000000 /* 100 ms */, 0, pf, IntPtr.Zero), what + " Initialize");
        }
        finally { Marshal.FreeHGlobal(pf); }
        return client;
    }

    static string AecState(IAudioClient2 capture)
    {
        object o;
        Guid iid = Native.IID_IAudioEffectsManager;
        if (capture.GetService(ref iid, out o) < 0 || o == null) return "unknown";  // before Windows 11 22H2
        IAudioEffectsManager m = (IAudioEffectsManager)o;
        IntPtr arr; uint n;
        if (m.GetAudioEffects(out arr, out n) < 0) return "unknown";
        string state = "off";
        try
        {
            int size = Marshal.SizeOf(typeof(AudioEffect));
            for (int i = 0; i < n; i++)
            {
                AudioEffect e = (AudioEffect)Marshal.PtrToStructure(new IntPtr(arr.ToInt64() + i * size), typeof(AudioEffect));
                if (e.id == Native.AUDIO_EFFECT_TYPE_ACOUSTIC_ECHO_CANCELLATION) { state = e.state == 1 ? "on" : "off"; break; }
            }
        }
        finally { Marshal.FreeCoTaskMem(arr); }
        return state;
    }

    static int Main()
    {
        IAudioClient2 cap, ren;
        IAudioCaptureClient capClient;
        IAudioRenderClient renClient;
        uint renFrames;
        string aecState, refSet = "no";
        try
        {
            IMMDeviceEnumerator en = (IMMDeviceEnumerator)new MMDeviceEnumeratorCom();
            IMMDevice micDev, spkDev;
            Check(en.GetDefaultAudioEndpoint(Native.eCapture, Native.eCommunications, out micDev), "no communications microphone");
            Check(en.GetDefaultAudioEndpoint(Native.eRender, Native.eCommunications, out spkDev), "no communications speaker");
            string spkId;
            Check(spkDev.GetId(out spkId), "render endpoint id");
            cap = Open(micDev, "capture");
            ren = Open(spkDev, "render");
            object o;
            Guid iid = Native.IID_IAcousticEchoCancellationControl;
            if (cap.GetService(ref iid, out o) >= 0 && o != null)  // the AEC lets us name its reference
                refSet = ((IAcousticEchoCancellationControl)o).SetEchoCancellationRenderEndpoint(spkId) >= 0 ? "yes" : "failed";
            aecState = AecState(cap);
            iid = Native.IID_IAudioCaptureClient;
            Check(cap.GetService(ref iid, out o), "IAudioCaptureClient");
            capClient = (IAudioCaptureClient)o;
            iid = Native.IID_IAudioRenderClient;
            Check(ren.GetService(ref iid, out o), "IAudioRenderClient");
            renClient = (IAudioRenderClient)o;
            Check(ren.GetBufferSize(out renFrames), "render GetBufferSize");
            Check(cap.Start(), "capture Start");
            Check(ren.Start(), "render Start");
        }
        catch (Exception ex) { return Fail(ex.Message); }
        long lat; ren.GetStreamLatency(out lat);
        string aec = aecState == "on" ? "system" : "none";
        Emit("{\"ev\":\"ready\",\"wasapi\":true,\"aec\":\"" + aec + "\",\"aec_effect\":\"" + aecState +
             "\",\"aec_reference_set\":\"" + refSet + "\",\"latency_ms\":" + (lat / 10000) + "}");

        // playback: stdin into a queue, the render thread keeps at most 40 ms buffered (the canceller's delay stays small)
        Queue<short> play = new Queue<short>();
        object playLock = new object();
        bool stop = false;
        Thread reader = new Thread(delegate ()
        {
            Stream stdin = Console.OpenStandardInput();
            byte[] buf = new byte[Tick * 2 * 4];
            int carry = -1;
            while (true)
            {
                int n = stdin.Read(buf, 0, buf.Length);
                if (n <= 0) break;
                lock (playLock)
                {
                    int i = 0;
                    if (carry >= 0) { play.Enqueue((short)(carry | (buf[0] << 8))); carry = -1; i = 1; }
                    for (; i + 1 < n; i += 2) play.Enqueue((short)(buf[i] | (buf[i + 1] << 8)));
                    if (i < n) carry = buf[i];
                }
            }
            stop = true;
        });
        reader.IsBackground = true;
        reader.Start();

        Thread render = new Thread(delegate ()
        {
            while (!stop)
            {
                uint pad;
                if (ren.GetCurrentPadding(out pad) < 0) break;
                int room = (int)Math.Min(renFrames - pad, (uint)(Rate * 40 / 1000) - Math.Min(pad, (uint)(Rate * 40 / 1000)));
                int have;
                lock (playLock) have = play.Count;
                int n = Math.Min(room, have);
                if (n > 0)
                {
                    IntPtr data;
                    if (renClient.GetBuffer((uint)n, out data) >= 0)
                    {
                        short[] tmp = new short[n];
                        lock (playLock) for (int i = 0; i < n; i++) tmp[i] = play.Dequeue();
                        Marshal.Copy(tmp, 0, data, n);
                        renClient.ReleaseBuffer((uint)n, 0);
                    }
                }
                Thread.Sleep(3);
            }
        });
        render.IsBackground = true;
        render.Start();

        // capture: out in 10 ms frames
        Stream stdout = Console.OpenStandardOutput();
        List<short> pending = new List<short>();
        try
        {
            while (!stop)
            {
                uint packet;
                Check(capClient.GetNextPacketSize(out packet), "GetNextPacketSize");
                if (packet == 0) { Thread.Sleep(3); continue; }
                IntPtr data; uint frames, flags; ulong dp, qp;
                Check(capClient.GetBuffer(out data, out frames, out flags, out dp, out qp), "capture GetBuffer");
                short[] got = new short[frames];
                if ((flags & Native.AUDCLNT_BUFFERFLAGS_SILENT) == 0) Marshal.Copy(data, got, 0, (int)frames);
                capClient.ReleaseBuffer(frames);
                pending.AddRange(got);
                while (pending.Count >= Tick)
                {
                    byte[] b = new byte[Tick * 2];
                    for (int i = 0; i < Tick; i++) { b[2 * i] = (byte)(pending[i] & 0xff); b[2 * i + 1] = (byte)((pending[i] >> 8) & 0xff); }
                    pending.RemoveRange(0, Tick);
                    stdout.Write(b, 0, b.Length);
                }
                stdout.Flush();
            }
        }
        catch (IOException) { }  // grounder-voice closed the pipe
        catch (Exception ex) { Emit("{\"ev\":\"notice\",\"msg\":\"" + Esc(ex.Message) + "\"}"); }
        stop = true;
        cap.Stop();
        ren.Stop();
        return 0;
    }
}

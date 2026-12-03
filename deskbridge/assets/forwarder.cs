// deskbridge TLS forwarder, loaded by tunnel.ps1 with Add-Type (compiled locally by Windows, nothing
// downloaded). Listens on 127.0.0.1:<free port>; every connection there is carried to the server's
// deskbridge bridge over TLS, after checking the certificate against the pinned SHA-256 and sending
// the tunnel secret. C#, not PowerShell: Windows PowerShell 5.1 cannot run scriptblock callbacks on
// the threads SslStream uses, and ssh's ProxyCommand stdio is unreliable under powershell.exe.
using System;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.IO;
using System.Text;
using System.Threading;

public static class DeskbridgeForwarder {
    static string host, pin, secret;
    static int port;
    public static string LastError = "";

    static bool Check(object sender, X509Certificate cert, X509Chain chain, SslPolicyErrors errors) {
        using (SHA256 sha = SHA256.Create()) {
            return BitConverter.ToString(sha.ComputeHash(cert.GetRawCertData())).Replace("-", "") == pin;
        }
    }

    static void Copy(Stream from, Stream to, ManualResetEvent done) {
        byte[] buf = new byte[65536];
        try {
            int n;
            while ((n = from.Read(buf, 0, buf.Length)) > 0) { to.Write(buf, 0, n); to.Flush(); }
        } catch (Exception) { }
        done.Set();
    }

    static void Serve(TcpClient local) {
        TcpClient tcp = new TcpClient();
        try {
            local.NoDelay = true;
            tcp.NoDelay = true;
            tcp.Connect(host, port);
            SslStream ssl = new SslStream(tcp.GetStream(), false, Check);
            ssl.AuthenticateAsClient("deskbridge", null, SslProtocols.Tls12, false);
            byte[] hello = Encoding.ASCII.GetBytes("DESKBRIDGE1 " + secret + "\n");
            ssl.Write(hello, 0, hello.Length);
            ssl.Flush();
            NetworkStream ls = local.GetStream();
            ManualResetEvent done = new ManualResetEvent(false);
            Thread up = new Thread(() => Copy(ls, ssl, done)); up.IsBackground = true; up.Start();
            Thread down = new Thread(() => Copy(ssl, ls, done)); down.IsBackground = true; down.Start();
            done.WaitOne();
        } catch (Exception e) {
            LastError = DateTime.Now.ToString("s") + " " + e.Message;
        } finally {
            tcp.Close();
            local.Close();
        }
    }

    // Listens on 127.0.0.1:<free port> and returns the port. Each connection gets its own TLS session.
    public static int Start(string h, int p, string pinHex, string sec) {
        host = h; port = p; pin = pinHex; secret = sec;
        TcpListener listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        Thread accept = new Thread(() => {
            while (true) {
                TcpClient c = listener.AcceptTcpClient();
                Thread w = new Thread(() => Serve(c)); w.IsBackground = true; w.Start();
            }
        });
        accept.IsBackground = true;
        accept.Start();
        return ((IPEndPoint)listener.LocalEndpoint).Port;
    }
}

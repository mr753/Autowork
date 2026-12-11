#!/usr/bin/env python3
import os, sys, json, re, threading, time, shutil, subprocess
import urllib.error, contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agen

PORT = 8765
LOCK = threading.Lock()
STATE = {}

SYS_PAHAM = (
    "Kamu asisten yang membaca teks instruksi misi konten media sosial. "
    "Ambil HANYA bagian yang berkaitan dengan isi konten video: pesan utama, "
    "poin penting, aturan konten (hashtag wajib, gaya musik), dan link folder "
    "Google Drive berisi bahan konten. Abaikan bagian lain seperti daftar "
    "akun atau platform, pemanasan akun, amplifikasi (like, komentar, share) "
    "dan laporan. Keluarkan JSON saja: "
    '{"pesan_utama":"satu kalimat","poin_penting":["..."],'
    '"hashtag_wajib":["#..."],"gaya_musik":"singkat",'
    '"link_bahan":"url folder Drive bahan konten, kosong jika tidak ada"}'
)


def reset_state():
    with LOCK:
        STATE.clear()
        STATE.update(state="idle", langkah="", persen=0, ringkasan="",
                     naskah=[], catatan=[], detail=[], video="",
                     caption="", caption_list=[], pesan="")


def set_state(**kw):
    with LOCK:
        STATE.update(kw)


def langkah(teks, persen):
    with LOCK:
        STATE["langkah"] = teks
        STATE["persen"] = max(STATE["persen"], int(persen))


def proses(b):
    if not b:
        return
    with LOCK:
        STATE["detail"] = (STATE["detail"] + [b])[-40:]
    if b.startswith("Mengunduh bahan"):
        langkah("📥 Mengunduh gambar dan video bahan...", 8)
    elif b.startswith("Bahan lama dihapus"):
        langkah("📥 Bahan baru siap dipakai", 12)
    elif b.startswith("1/4"):
        langkah("✍️ Menulis naskah narasi...", 18)
    elif b.startswith("2/4"):
        langkah("🎙️ Membuat suara dan potongan video...", 28)
    elif b.startswith("adegan"):
        m = re.match(r"adegan (\d+)/(\d+)", b)
        if m:
            i, n = int(m.group(1)), int(m.group(2))
            langkah(f"🎙️ Membuat adegan {i} dari {n}...", 28 + 55 * i / n)
    elif b.startswith("3/4"):
        langkah("🎞️ Menyusun video akhir...", 85)
    elif b.startswith("4/4"):
        langkah("💾 Menyimpan hasil...", 95)
    elif b.startswith("- "):
        with LOCK:
            STATE["naskah"].append(b[2:])
    elif b.startswith("Server Gemini sibuk") or b.startswith("Koneksi bermasalah"):
        with LOCK:
            STATE["langkah"] = "⏳ Server Gemini sedang sibuk, mencoba lagi otomatis..."
    elif "ubtitle" in b:
        with LOCK:
            STATE["catatan"].append(
                "Subtitle tidak bisa dibuat di HP ini, video tetap jadi tanpa subtitle.")


class Penangkap:
    def __init__(self):
        self.buf = ""

    def write(self, s):
        self.buf += s
        while "\n" in self.buf:
            baris, self.buf = self.buf.split("\n", 1)
            proses(baris.strip())
        return len(s)

    def flush(self):
        pass


def gemini_json(system, teks, key):
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": teks}]}],
        "generationConfig": {"responseMimeType": "application/json",
                             "temperature": 0.3},
    }
    model = agen.MODEL
    for percobaan in range(2):
        try:
            d = agen.http(f"{agen.API}/models/{model}:generateContent", key, body)
            t = d["candidates"][0]["content"]["parts"][0]["text"].strip()
            if t.startswith("```"):
                t = t.strip("`")
                if t.startswith("json"):
                    t = t[4:]
            agen.MODEL = model
            return json.loads(t)
        except urllib.error.HTTPError as e:
            if e.code == 404 and percobaan == 0:
                model = agen.pilih_model(key)
                continue
            if e.code == 429:
                raise agen.Gagal("Kuota gratis Gemini habis. Coba lagi nanti.")
            if e.code in (400, 403):
                raise agen.Gagal("Kunci Gemini ditolak. Ganti kunci lalu coba lagi.")
            if e.code >= 500:
                raise agen.Gagal("Server Gemini sedang sibuk. Tunggu beberapa menit lalu coba lagi.")
            raise agen.Gagal(f"Gemini error {e.code}")
        except (KeyError, IndexError, ValueError):
            raise agen.Gagal("Balasan Gemini tidak terbaca, coba lagi.")
    raise agen.Gagal("Gagal memahami misi.")


def pahami_misi(misi, key):
    info = gemini_json(SYS_PAHAM, misi, key)
    link = (info.get("link_bahan") or "").strip()
    if not link or link not in misi:
        m = re.search(r"https://drive\.google\.com/drive/folders/[^\s)>\]]+", misi)
        link = m.group(0) if m else ""
    info["link_bahan"] = link
    return info


def susun_brief(info):
    p = ["PESAN UTAMA: " + (info.get("pesan_utama") or "")]
    pts = info.get("poin_penting") or []
    if pts:
        p.append("POIN PENTING (arah isi, bukan caption):\n" +
                 "\n".join("- " + x for x in pts))
    hs = info.get("hashtag_wajib") or []
    if hs:
        p.append("HASHTAG WAJIB: " + " ".join(hs))
    p.append("ATURAN: caption sesuai isi konten, maksimal 5 hashtag umum, "
             "nada tenang dan informatif.")
    return "\n".join(p)


def teks_ringkasan(info, dari_link):
    b = [f"🎯 Pesan utama: {info.get('pesan_utama') or '-'}",
         f"📌 Poin penting: {len(info.get('poin_penting') or [])} hal"]
    hs = info.get("hashtag_wajib") or []
    if hs:
        b.append("#️⃣ Hashtag wajib: " + " ".join(hs))
    if info.get("gaya_musik"):
        b.append(f"🎵 Musik disarankan: {info['gaya_musik']} "
                 "(taruh file .mp3 di folder ~/misi/musik)")
    b.append("📁 Bahan: " + ("diambil dari link Drive di misi"
                             if dari_link else "memakai bahan yang sudah ada"))
    return "\n".join(b)


def kerja(misi, suara, sub, ulang):
    mulai_t = time.time()
    try:
        c = agen.load_conf()
        c["suara"], c["subtitle"] = suara, sub
        agen.save_conf(c)
        key = agen.get_key()
        langkah("🧠 Membaca dan memahami misi...", 3)
        info = pahami_misi(misi, key)
        link = info["link_bahan"]
        ada = bool(agen.daftar_bahan())
        pakai_link = bool(link) and (ulang or not ada or
                                     link != agen.load_conf().get("link_terakhir"))
        set_state(ringkasan=teks_ringkasan(info, bool(link)))
        with contextlib.redirect_stdout(Penangkap()):
            if pakai_link:
                agen.ganti_bahan(link)
                c = agen.load_conf()
                c["link_terakhir"] = link
                agen.save_conf(c)
            elif not ada:
                raise agen.Gagal("Bahan belum ada dan link Drive tidak ditemukan "
                                 "di teks misi.")
            agen.buat_video(susun_brief(info), suara)
        hasil = [f for f in os.listdir(agen.HASIL) if f.endswith(".mp4")
                 and os.path.getmtime(os.path.join(agen.HASIL, f)) >= mulai_t - 1]
        if not hasil:
            raise agen.Gagal("Video tidak ditemukan setelah proses selesai.")
        nama = sorted(hasil)[-1]
        capf = os.path.join(agen.HASIL, nama[:-4] + "_caption.txt")
        cap = open(capf).read() if os.path.exists(capf) else ""
        bagian = re.split(r"^=== (.+?) ===$", cap, flags=re.M)
        daftar = [{"nama": bagian[i].title(), "teks": bagian[i + 1].strip()}
                  for i in range(1, len(bagian) - 1, 2)]
        set_state(state="done", persen=100, langkah="✅ Video selesai!",
                  video=nama, caption=cap, caption_list=daftar)
    except agen.Gagal as e:
        set_state(state="error", pesan=str(e))
    except Exception as e:
        set_state(state="error", pesan=f"{type(e).__name__}: {e}")


def status():
    with LOCK:
        s = dict(STATE)
    c = agen.load_conf()
    s["perlu_key"] = not (os.environ.get("GEMINI_API_KEY") or c.get("key"))
    s["jumlah_bahan"] = len(agen.daftar_bahan())
    s["suara"] = c.get("suara", agen.SUARA["1"])
    s["subtitle"] = c.get("subtitle", True)
    return s


def mulai(d):
    misi = (d.get("misi") or "")
    for ch in ("\u2060", "\u200b", "\ufeff"):
        misi = misi.replace(ch, "")
    misi = misi.strip()
    if len(misi) < 30:
        return {"error": "Teks misi terlalu pendek. Tempel misi lengkap."}
    if not (os.environ.get("GEMINI_API_KEY") or agen.load_conf().get("key")):
        return {"error": "Kunci Gemini belum diisi."}
    with LOCK:
        if STATE.get("state") == "running":
            return {"error": "Masih ada video yang sedang dibuat."}
    reset_state()
    set_state(state="running", langkah="Memulai...", persen=1)
    threading.Thread(target=kerja, daemon=True, args=(
        misi, d.get("suara") or agen.SUARA["1"],
        bool(d.get("subtitle", True)), bool(d.get("unduh_ulang")))).start()
    return {"ok": True}


HTML = r"""<!doctype html>
<html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pembuat Video Misi</title>
<style>
:root{--bg:#0f172a;--card:#1e293b;--tx:#f1f5f9;--mut:#94a3b8;--ac:#22c55e}
*{box-sizing:border-box}
body{margin:0 auto;max-width:640px;padding:16px;font-family:system-ui,sans-serif;
background:var(--bg);color:var(--tx);line-height:1.5}
h1{font-size:1.4rem;margin:8px 0 2px}
.sub{color:var(--mut);margin:0 0 8px}
.card{background:var(--card);border-radius:16px;padding:16px;margin:14px 0;display:none}
.card.on{display:block}
h2{font-size:1.05rem;margin:0 0 10px}
textarea{width:100%;min-height:230px;border-radius:12px;border:1px solid #334155;
background:#0b1220;color:var(--tx);padding:12px;font-size:1rem}
input[type=text],select{width:100%;padding:12px;border-radius:10px;border:1px solid #334155;
background:#0b1220;color:var(--tx);font-size:1rem;margin:6px 0}
label{display:block;margin:12px 0 4px;color:var(--mut);font-size:.9rem;font-weight:700}
.cek{display:flex;gap:10px;align-items:center;margin:10px 0;color:var(--tx)}
.cek input{width:20px;height:20px}
button{width:100%;padding:16px;font-size:1.1rem;font-weight:700;border:0;
border-radius:14px;background:var(--ac);color:#04210f;margin-top:12px}
button:disabled{opacity:.5}
.btn2{background:#334155;color:var(--tx);font-size:1rem;padding:12px}
.bar{height:14px;background:#0b1220;border-radius:99px;overflow:hidden;margin:10px 0}
.bar>div{height:100%;width:0;background:var(--ac);transition:width .6s}
.pre{white-space:pre-wrap;background:#0b1220;border-radius:12px;padding:12px;font-size:.95rem}
.err{background:#450a0a;color:#fecaca;border-radius:12px;padding:12px;white-space:pre-wrap}
.cat{color:#fde68a;margin:6px 0}
video{width:100%;border-radius:12px;background:#000;max-height:70vh}
a.unduh{display:block;text-align:center;text-decoration:none;margin-top:12px;
padding:14px;border-radius:14px;background:#2563eb;color:#fff;font-weight:700}
details{color:var(--mut);margin-top:10px;font-size:.85rem}
.foot{color:var(--mut);font-size:.85rem;text-align:center;margin:20px 0}
<style>
.menu{display:flex;gap:10px;margin-bottom:20px}
.menu button{margin:0;padding:10px;flex:1;background:#334155}
.menu button.on{background:var(--ac);color:#04210f}
</style></head><body>
<div class="menu">
<button class="on" onclick="pindah(1)">Akun 1 (Video)</button>
<button onclick="pindah(2)">Akun 2 (Engagement)</button>
</div>
<script>
function pindah(n){
  document.querySelectorAll('.menu button').forEach((b,i)=>b.classList.toggle('on',i===n-1));
  document.getElementById('akun1').classList.toggle('on',n===1);
  document.getElementById('akun2').classList.toggle('on',n===2);
}
</script>
<h1>🎬 Pembuat Video Misi</h1>
<p class="sub">Tempel misi, tekan tombol, video jadi.</p>

<div id="akun1" class="on">
<div class="card" id="kartukey">
<h2>🔑 Masukkan kunci Gemini (sekali saja)</h2>
<p class="sub">Gratis di aistudio.google.com/apikey</p>
<input type="text" id="key" placeholder="Tempel kunci di sini" autocomplete="off">
<button class="btn2" onclick="simpanKey()">Simpan kunci</button>
</div>

<div class="card on" id="kartumisi">
<h2>1. Tempel teks misi lengkap</h2>
<textarea id="misi" placeholder="Tempel seluruh teks misi di sini..."></textarea>
<label for="suara">Suara narasi</label>
<select id="suara">
<option value="id-ID-ArdiNeural">Pria (Ardi)</option>
<option value="id-ID-GadisNeural">Wanita (Gadis)</option>
</select>
<div class="cek"><input type="checkbox" id="sub" checked><span>Tambahkan subtitle di video</span></div>
<div class="cek"><input type="checkbox" id="ulang"><span>Unduh ulang bahan dari Drive</span></div>
<button id="btn" onclick="mulai()">🎬 Buat Video</button>
<p class="sub" id="info"></p>
</div>

<div class="card" id="kartuproses">
<h2 id="langkah">Memulai...</h2>
<div class="bar"><div id="bar"></div></div>
<div class="sub" id="persen">0%</div>
<div id="boxring" style="display:none">
<h2>Misi yang saya pahami</h2><div class="pre" id="ringkasan"></div></div>
<div id="catatan"></div>
<div class="err" id="err" style="display:none"></div>
<details><summary>Detail teknis</summary><div class="pre" id="detail"></div></details>
</div>

<div class="card" id="kartuhasil">
<h2>✅ Hasil</h2>
<video id="vid" controls playsinline></video>
<a class="unduh" id="unduh" href="#">⬇️ Unduh video</a>
<h2 style="margin-top:18px">Caption per platform</h2>
<div id="captions"></div>
<h2 style="margin-top:18px">Naskah narasi</h2>
<div class="pre" id="naskah"></div>
<p class="sub">Video dan caption juga tersalin otomatis ke folder Download di HP.</p>
</div>
</div>

<div id="akun2" class="card">
<h2>🚧 Fitur Akun 2 sedang dikembangkan...</h2>
</div>

<p class="foot">Upload ke media sosial tetap kamu lakukan sendiri dari akunmu.</p>

<script>
const $=id=>document.getElementById(id);
let timer=null,awal=true;
async function api(p,o){const r=await fetch(p,o);return r.json();}
async function mulai(){
  const misi=$('misi').value.trim();
  if(misi.length<30){alert('Tempel teks misi lengkap dulu ya.');return;}
  $('btn').disabled=true;
  const r=await api('/mulai',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({misi,suara:$('suara').value,subtitle:$('sub').checked,unduh_ulang:$('ulang').checked})});
  if(r.error){alert(r.error);$('btn').disabled=false;return;}
  $('kartuhasil').classList.remove('on');$('vid').dataset.f='';
  poll();
}
async function simpanKey(){
  const k=$('key').value.trim();
  if(k.length<10){alert('Kunci tampak terlalu pendek.');return;}
  await api('/key',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key:k})});
  $('key').value='';poll();
}
async function poll(){
  clearTimeout(timer);
  let s;try{s=await api('/status');}catch(e){timer=setTimeout(poll,3000);return;}
  render(s);
  if(s.state==='running')timer=setTimeout(poll,1500);
}
function render(s){
  if(awal){$('suara').value=s.suara;$('sub').checked=s.subtitle;awal=false;}
  $('kartukey').classList.toggle('on',s.perlu_key);
  const sibuk=s.state==='running';
  $('btn').disabled=sibuk||s.perlu_key;
  $('btn').textContent=sibuk?'⏳ Sedang dibuat...':'🎬 Buat Video';
  $('info').textContent=s.jumlah_bahan+' file bahan tersimpan di HP';
  $('kartuproses').classList.toggle('on',s.state!=='idle');
  $('langkah').textContent=s.langkah||'';
  $('bar').style.width=s.persen+'%';
  $('persen').textContent=s.persen+'%';
  $('boxring').style.display=s.ringkasan?'block':'none';
  $('ringkasan').textContent=s.ringkasan||'';
  $('catatan').innerHTML='';
  (s.catatan||[]).forEach(c=>{const d=document.createElement('div');d.className='cat';d.textContent='⚠️ '+c;$('catatan').appendChild(d);});
  $('err').style.display=s.state==='error'?'block':'none';
  $('err').textContent=s.pesan?('❌ '+s.pesan):'';
  $('detail').textContent=(s.detail||[]).join('\n');
  if(s.state==='done'&&s.video){
    $('kartuhasil').classList.add('on');
    if($('vid').dataset.f!==s.video){
      $('vid').dataset.f=s.video;
      $('vid').src='/video/'+encodeURIComponent(s.video);
      $('unduh').href='/video/'+encodeURIComponent(s.video)+'?unduh=1';
    }
    const box=$('captions');box.innerHTML='';
    (s.caption_list&&s.caption_list.length?s.caption_list:[{nama:'Caption',teks:s.caption||''}]).forEach(c=>{
      const w=document.createElement('div');
      const h=document.createElement('label');h.textContent=c.nama;
      const t=document.createElement('div');t.className='pre';t.textContent=c.teks;
      const b=document.createElement('button');b.className='btn2';b.textContent='📋 Salin caption '+c.nama;
      b.onclick=()=>navigator.clipboard.writeText(c.teks).then(()=>alert('Caption '+c.nama+' tersalin'));
      w.append(h,t,b);box.appendChild(w);});
    $('naskah').textContent=(s.naskah||[]).join('\n\n');
  }
}
poll();
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def kirim(self, kode, tipe, data):
        self.send_response(kode)
        self.send_header("Content-Type", tipe)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def json(self, obj):
        self.kirim(200, "application/json; charset=utf-8",
                   json.dumps(obj, ensure_ascii=False).encode())

    def do_GET(self):
        p = urlparse(self.path)
        try:
            if p.path == "/":
                self.kirim(200, "text/html; charset=utf-8", HTML.encode())
            elif p.path == "/status":
                self.json(status())
            elif p.path.startswith("/video/"):
                nama = os.path.basename(unquote(p.path[7:]))
                f = os.path.join(agen.HASIL, nama)
                if nama.endswith(".mp4") and os.path.isfile(f):
                    self.kirim_file(f, "unduh=1" in (p.query or ""))
                else:
                    self.kirim(404, "text/plain", b"tidak ada")
            else:
                self.kirim(404, "text/plain", b"tidak ada")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def kirim_file(self, f, unduh):
        size = os.path.getsize(f)
        start, end, kode = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            try:
                if a:
                    start = int(a)
                    if b:
                        end = min(int(b), size - 1)
                elif b:
                    start = max(size - int(b), 0)
                kode = 206
            except ValueError:
                start, end, kode = 0, size - 1, 200
        panjang = end - start + 1
        self.send_response(kode)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(panjang))
        if kode == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if unduh:
            self.send_header("Content-Disposition",
                             f'attachment; filename="{os.path.basename(f)}"')
        self.end_headers()
        with open(f, "rb") as fh:
            fh.seek(start)
            sisa = panjang
            while sisa > 0:
                chunk = fh.read(min(65536, sisa))
                if not chunk:
                    break
                self.wfile.write(chunk)
                sisa -= len(chunk)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            data = {}
        p = urlparse(self.path).path
        try:
            if p == "/mulai":
                self.json(mulai(data))
            elif p == "/key":
                c = agen.load_conf()
                c["key"] = (data.get("key") or "").strip()
                agen.save_conf(c)
                self.json({"ok": True})
            else:
                self.kirim(404, "text/plain", b"tidak ada")
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    for d in (agen.BAHAN, agen.HASIL, agen.MUSIK):
        os.makedirs(d, exist_ok=True)
    reset_state()
    if shutil.which("termux-wake-lock"):
        try:
            subprocess.run(["termux-wake-lock"], timeout=10,
                           capture_output=True)
        except Exception:
            pass
    url = f"http://127.0.0.1:{PORT}"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError:
        print("Server sudah berjalan. Buka:", url)
        if shutil.which("termux-open-url"):
            subprocess.Popen(["termux-open-url", url])
        return
    print("=" * 40)
    print(" PEMBUAT VIDEO MISI sedang berjalan")
    print(" Buka di browser HP:", url)
    print(" Berhenti: tekan CTRL + C")
    print("=" * 40)
    if shutil.which("termux-open-url"):
        subprocess.Popen(["termux-open-url", url])
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nDihentikan.")


if __name__ == "__main__":
    main()

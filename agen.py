#!/usr/bin/env python3
import os, sys, json, subprocess, argparse, urllib.request, urllib.error
import shutil, time, textwrap, sqlite3, re, csv, urllib.parse
from contextlib import closing

HOME = os.path.expanduser("~")
BASE = os.path.join(HOME, "misi")
BAHAN = os.path.join(BASE, "bahan")
BAHAN_BARU = os.path.join(BASE, "bahan_baru")
MUSIK = os.path.join(BASE, "musik")
HASIL = os.path.join(BASE, "hasil")
TMP = os.path.join(BASE, "tmp")
CONF = os.path.join(HOME, ".misi", "config.json")
DB = os.path.join(HOME, ".misi", "misi.db")
FPS = 25
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")
VID_EXT = (".mp4", ".mov", ".mkv", ".webm")
API = "https://generativelanguage.googleapis.com/v1beta"
MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
ZOOM_MAKS = 1.05      # 1.0 = tanpa zoom sama sekali
DURASI_SHOT = 3.5     # detik per potongan klip
EFEK = ["in", "kanan", "out", "kiri", "bawah"]
SUARA = {"1": "id-ID-ArdiNeural", "2": "id-ID-GadisNeural"}

SYSTEM = (
    "Kamu penulis naskah video pendek berbahasa Indonesia untuk media sosial. "
    "Ubah brief misi menjadi naskah narasi. Aturan: total 90-110 kata "
    "(sekitar 35-45 detik); 4 sampai 6 adegan; nada tenang dan informatif; "
    "angka dan klaim harus disebut sebagai pernyataan sumbernya "
    "(sebut sumber SEKALI saja di adegan pertama, misalnya 'menurut pernyataan ...', "
    "jangan diulang di adegan lain), bukan fakta mutlak; "
    "pesan utama dan nama program utama dalam brief wajib disebut; "
    "adegan pertama menarik perhatian dan adegan terakhir berisi ajakan singkat; "
    "tulis angka dengan huruf agar enak dibaca mesin suara; "
    "tanpa hashtag, emoji, atau tanda kutip di narasi; "
    "jangan menambah fakta yang tidak ada di brief. "
    "Keluarkan JSON saja: "
    '{"adegan":["narasi 1","narasi 2"],"caption":{"instagram":"...",'
    '"threads":"...","facebook":"...","tiktok":"...","x":"...","youtube":"..."}}. '
    "Buat SATU caption untuk TIAP platform, masing-masing dengan gaya dan "
    "panjang yang cocok untuk platform itu: instagram (2-3 kalimat, hangat, "
    "hashtag di akhir); threads (santai seperti percakapan, 1-2 kalimat, "
    "mengajak berdiskusi); facebook (3-4 kalimat, informatif); tiktok "
    "(singkat dan menarik, maksimal 2 kalimat); x (maksimal 240 karakter "
    "termasuk hashtag); youtube (format Shorts: baris pertama berupa judul "
    "maksimal 70 karakter, lalu deskripsi 2 kalimat, hashtag di akhir). "
    "Isi tiap caption sesuai isi video dan jangan menambah fakta di luar "
    "brief. Setiap caption memakai maksimal 5 hashtag umum dan wajib memuat "
    "hashtag wajib jika disebut di brief, ditulis di dalam teks caption."
)


class Gagal(Exception):
    pass


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise Gagal("Perintah gagal: " + " ".join(cmd[:2]) + "\n" + r.stderr[-600:])
    return r.stdout


# ---------- konfigurasi ----------
def load_conf():
    try:
        with open(CONF) as f:
            return json.load(f)
    except Exception:
        return {}


def save_conf(c):
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    with open(CONF, "w") as f:
        json.dump(c, f)
    os.chmod(CONF, 0o600)


def get_key():
    k = os.environ.get("GEMINI_API_KEY") or load_conf().get("key")
    if k:
        return k
    return ubah_key()


def ubah_key():
    print("Buat key gratis di https://aistudio.google.com/apikey")
    k = input("Tempel API key: ").strip()
    c = load_conf()
    c["key"] = k
    save_conf(c)
    return k


# ---------- Gemini ----------
def http(url, key, body=None):
    data = json.dumps(body).encode() if body else None
    for percobaan in range(5):
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json",
                     "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (500, 502, 503, 504) and percobaan < 4:
                tunggu = 4 * (percobaan + 1)
                print(f"Server Gemini sibuk, mencoba lagi dalam {tunggu} detik ({percobaan + 1}/4)...")
                time.sleep(tunggu)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if percobaan < 4:
                print("Koneksi bermasalah, mencoba lagi...")
                time.sleep(3)
                continue
            raise


def pilih_model(key):
    d = http(f"{API}/models?pageSize=200", key)
    ms = [m["name"].split("/")[-1] for m in d.get("models", [])
          if "generateContent" in m.get("supportedGenerationMethods", [])
          and "flash" in m["name"]
          and not any(x in m["name"] for x in ("lite", "image", "tts", "live"))]
    if not ms:
        raise Gagal("Tidak ada model Gemini flash untuk key ini.")
    return sorted(ms)[-1]


def tulis_naskah(misi, key):
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": misi}]}],
        "generationConfig": {"responseMimeType": "application/json",
                             "temperature": 0.7},
    }
    model = MODEL
    for percobaan in range(2):
        try:
            d = http(f"{API}/models/{model}:generateContent", key, body)
            teks = d["candidates"][0]["content"]["parts"][0]["text"].strip()
            if teks.startswith("```"):
                teks = teks.strip("`")
                if teks.startswith("json"):
                    teks = teks[4:]
            n = json.loads(teks)
            if not n.get("adegan"):
                raise Gagal("Naskah kosong, coba ulang.")
            return n
        except urllib.error.HTTPError as e:
            if e.code == 404 and percobaan == 0:
                model = pilih_model(key)
                print("Model diganti otomatis ke:", model)
                continue
            if e.code == 429:
                raise Gagal("Kuota gratis Gemini habis. Coba lagi nanti.")
            if e.code in (400, 403):
                raise Gagal("API key ditolak. Ganti key lewat menu 6.")
            if e.code >= 500:
                raise Gagal("Server Gemini sedang sibuk. Tunggu beberapa menit lalu coba lagi.")
            raise Gagal(f"Gemini error {e.code}")
        except (KeyError, IndexError, ValueError):
            raise Gagal("Balasan Gemini tidak bisa dibaca, coba ulang.")
    raise Gagal("Gagal membuat naskah.")


# ---------- media ----------
def durasi(f):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "csv=p=0", f])
    return float(out.strip())


def daftar_bahan(folder=None):
    folder = folder or BAHAN
    hasil = []
    for root, _, files in os.walk(folder):
        for f in files:
            if f.lower().endswith(IMG_EXT + VID_EXT):
                hasil.append(os.path.join(root, f))
    return sorted(hasil)


_cache = {}


def siapkan_gambar(media):
    """Normalisasi gambar (putaran EXIF, format) lalu baca ukurannya."""
    if media in _cache:
        return _cache[media]
    png = os.path.join(TMP, f"n{len(_cache)}.png")
    run(["ffmpeg", "-y", "-i", media, "-frames:v", "1", png])
    o = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", png])
    w, h = o.strip().split("x")[:2]
    _cache[media] = (png, int(w), int(h))
    return _cache[media]


BG = ("[a]scale=1080:1920:force_original_aspect_ratio=increase,"
      "crop=1080:1920,boxblur=40:6[bg];")


def filter_gambar(w, h, d, efek):
    s = min(1080 / w, 1920 / h)
    fw = max(int(w * s) // 2 * 2, 2)
    fh = max(int(h * s) // 2 * 2, 2)
    uw = max(int(fw * 1.5) // 2 * 2, 2)
    uh = max(int(fh * 1.5) // 2 * 2, 2)
    D = max(int(d * FPS), 1)
    ZM = ZOOM_MAKS
    cx, cy = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if efek == "in":
        z, x, y = f"1+({ZM}-1)*on/{D}", cx, cy
    elif efek == "out":
        z, x, y = f"{ZM}-({ZM}-1)*on/{D}", cx, cy
    elif efek == "kanan":
        z, x, y = f"{ZM}", f"(iw-iw/zoom)*on/{D}", cy
    elif efek == "kiri":
        z, x, y = f"{ZM}", f"(iw-iw/zoom)*(1-on/{D})", cy
    else:  # bawah
        z, x, y = f"{ZM}", cx, f"(ih-ih/zoom)*on/{D}"
    zp = (f"zoompan=z='{z}':x='{x}':y='{y}':d={D}:"
          f"s={fw}x{fh}:fps={FPS}")
    return ("[0:v]split=2[a][b];" + BG +
            f"[b]scale={uw}:{uh},setsar=1,{zp}[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]")


def filter_video():
    return ("[0:v]split=2[a][b];" + BG +
            "[b]scale=1080:1920:force_original_aspect_ratio=decrease,setsar=1[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={FPS},format=yuv420p[v]")


def buat_shot(media, d, k, out):
    enc = ["-map", "[v]", "-t", f"{d:.2f}", "-c:v", "libx264",
           "-preset", "veryfast", "-an", out]
    if media.lower().endswith(IMG_EXT):
        png, w, h = siapkan_gambar(media)
        fc = filter_gambar(w, h, d, EFEK[k % len(EFEK)])
        run(["ffmpeg", "-y", "-i", png, "-filter_complex", fc] + enc)
    else:
        vd = durasi(media)
        pre, start = [], 0.0
        if vd < d:
            pre = ["-stream_loop", "-1"]
        else:
            frac = [0.5, 0.1, 0.8, 0.3, 0.65][k % 5]
            start = (vd - d) * frac
        run(["ffmpeg", "-y"] + pre + ["-ss", f"{start:.2f}", "-i", media,
             "-filter_complex", filter_video()] + enc)


def tts(teks, out, voice):
    tf = out + ".txt"
    with open(tf, "w") as f:
        f.write(teks)
    run(["edge-tts", "--voice", voice, "--file", tf, "--write-media", out])


# ---------- subtitle ----------
def cari_font():
    pref = ["Roboto-Bold.ttf", "Roboto-Medium.ttf", "Roboto-Regular.ttf",
            "DroidSans-Bold.ttf", "DroidSans.ttf", "NotoSans-Bold.ttf",
            "NotoSans-Regular.ttf"]
    folder = ["/system/fonts",
              os.path.join(os.environ.get("PREFIX", ""), "share", "fonts")]
    for n in pref:
        for d in folder:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    for d in folder:
        for root, _, files in os.walk(d):
            for f in sorted(files):
                if f.lower().endswith(".ttf"):
                    return os.path.join(root, f)
    return None


def filter_sub(teks, dur, i):
    font = cari_font()
    potong, cur = [], ""
    for k in teks.split():
        if cur and len(cur) + len(k) + 1 > 44:
            potong.append(cur)
            cur = k
        else:
            cur = (cur + " " + k).strip()
    if cur:
        potong.append(cur)
    total = sum(len(x) for x in potong) or 1
    t, filt = 0.0, []
    for j, x in enumerate(potong):
        sd = dur * len(x) / total
        tf = os.path.join(TMP, f"t{i}_{j}.txt")
        with open(tf, "w") as f:
            f.write(textwrap.fill(x, 24))
        filt.append(
            f"drawtext=fontfile={font}:textfile={tf}:expansion=none:"
            f"fontsize=56:fontcolor=white:borderw=4:bordercolor=black:"
            f"line_spacing=8:x=(w-text_w)/2:y=h*0.62:"
            f"enable='between(t,{t:.2f},{t + sd:.2f})'")
        t += sd
    return ",".join(filt)


# ---------- bahan ----------
def ganti_bahan(url):
    shutil.rmtree(BAHAN_BARU, ignore_errors=True)
    print("Mengunduh bahan baru...")
    run(["gdown", "--folder", url, "-O", BAHAN_BARU])
    baru = daftar_bahan(BAHAN_BARU)
    if not baru:
        shutil.rmtree(BAHAN_BARU, ignore_errors=True)
        raise Gagal("Tidak ada gambar/video di folder itu. Bahan lama tetap aman.")
    shutil.rmtree(BAHAN, ignore_errors=True)
    os.rename(BAHAN_BARU, BAHAN)
    print(f"Bahan lama dihapus. Bahan baru: {len(baru)} file.")


# ---------- pembuat video ----------
def buat_video(misi, voice):
    bahan = daftar_bahan()
    if not bahan:
        raise Gagal(f"Bahan kosong. Isi dulu lewat menu 1 atau folder {BAHAN}")

    cek_duplikat(misi)
    key = get_key()
    print("1/4 Menulis naskah...")
    n = tulis_naskah(misi, key)
    adegan = n["adegan"]
    print("\n".join(f"  - {s}" for s in adegan))

    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(TMP)
    os.makedirs(HASIL, exist_ok=True)
    _cache.clear()

    print("2/4 Membuat suara & klip...")
    sub_on = load_conf().get("subtitle", True)
    if sub_on and not cari_font():
        print("  Font tidak ditemukan, subtitle dilewati.")
        sub_on = False
    g, usage, scenes = 0, {}, []
    for i, teks in enumerate(adegan):
        mp3 = os.path.join(TMP, f"a{i}.mp3")
        tts(teks, mp3, voice)
        d = durasi(mp3) + 0.3
        jml = max(1, round(d / DURASI_SHOT))
        daftar = []
        for j in range(jml):
            media = bahan[g % len(bahan)]
            g += 1
            k = usage.get(media, 0)
            usage[media] = k + 1
            sh = os.path.join(TMP, f"sh{i}_{j}.mp4")
            buat_shot(media, d / jml, k, sh)
            daftar.append(sh)
        lst = os.path.join(TMP, f"l{i}.txt")
        with open(lst, "w") as f:
            for s in daftar:
                f.write(f"file '{s}'\n")
        sc = os.path.join(TMP, f"s{i}.mp4")
        vf = filter_sub(teks, d - 0.3, i) if sub_on else None
        dasar = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                 "-i", mp3, "-af", "apad", "-map", "0:v", "-map", "1:a"]
        akhir = ["-t", f"{d:.2f}", "-c:v", "libx264", "-preset", "veryfast",
                 "-pix_fmt", "yuv420p", "-r", str(FPS),
                 "-c:a", "aac", "-ar", "44100", "-ac", "2", sc]
        try:
            run(dasar + (["-vf", vf] if vf else []) + akhir)
        except Gagal:
            if not vf:
                raise
            print("  Subtitle gagal dibuat, lanjut tanpa subtitle.")
            sub_on = False
            run(dasar + akhir)
        scenes.append(sc)
        print(f"  adegan {i + 1}/{len(adegan)} selesai")

    print("3/4 Merangkai video...")
    lst = os.path.join(TMP, "list.txt")
    with open(lst, "w") as f:
        for s in scenes:
            f.write(f"file '{s}'\n")
    gabung = os.path.join(TMP, "gabung.mp4")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
         "-c", "copy", gabung])

    nama = time.strftime("video_%Y%m%d_%H%M%S")
    out = os.path.join(HASIL, nama + ".mp4")
    musik = sorted(f for f in os.listdir(MUSIK) if f.lower().endswith(".mp3")) \
        if os.path.isdir(MUSIK) else []
    if musik:
        run(["ffmpeg", "-y", "-i", gabung, "-stream_loop", "-1", "-i",
             os.path.join(MUSIK, musik[0]), "-filter_complex",
             "[1:a]volume=0.12[m];[0:a][m]amix=inputs=2:duration=first"
             ":dropout_transition=0[a]",
             "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac",
             "-shortest", out])
    else:
        shutil.copy(gabung, out)

    capd = n.get("caption", "")
    if isinstance(capd, dict):
        urut = [("instagram", "INSTAGRAM"), ("threads", "THREADS"),
                ("facebook", "FACEBOOK"), ("tiktok", "TIKTOK"),
                ("x", "X / TWITTER"), ("youtube", "YOUTUBE SHORTS")]
        cap = "\n\n".join(f"=== {judul} ===\n{capd.get(k, '')}"
                          for k, judul in urut)
    else:
        cap = str(capd) + "\n" + " ".join(n.get("hashtag", []))
    capf = os.path.join(HASIL, nama + "_caption.txt")
    with open(capf, "w") as f:
        f.write(cap)

    print("4/4 Menyimpan...")
    dl = os.path.join(HOME, "storage", "shared", "Download")
    if os.path.isdir(dl):
        shutil.copy(out, os.path.join(dl, nama + ".mp4"))
        shutil.copy(capf, os.path.join(dl, nama + "_caption.txt"))
        print("Salinan ada di folder Download.")
    try:
        pid = simpan_proyek(misi, out, capf, voice, len(adegan))
        print(f"Tercatat di Riwayat Proyek: #{pid}")
    except sqlite3.Error as e:
        print("Peringatan: riwayat tidak tersimpan:", e)
    print("\nSELESAI:", out)
    print("\nCaption:\n" + cap)


# ---------- riwayat proyek & bukti akun 2 ----------
PLATFORM = [("instagram", "Instagram", "IG"), ("threads", "Threads", "TH"),
            ("facebook", "Facebook", "FB"), ("tiktok", "TikTok", "TT"),
            ("x", "X / Twitter", "X"), ("youtube", "YouTube", "YT")]
NAMA_PLATFORM = {k: n for k, n, _ in PLATFORM}
SINGKAT = {k: s for k, _, s in PLATFORM}
DOMAIN = [("instagram.com", "instagram"), ("threads.net", "threads"),
          ("threads.com", "threads"), ("facebook.com", "facebook"),
          ("fb.watch", "facebook"), ("fb.com", "facebook"),
          ("tiktok.com", "tiktok"), ("twitter.com", "x"), ("x.com", "x"),
          ("youtube.com", "youtube"), ("youtu.be", "youtube")]
AKSI = ["like", "komentar", "share"]
AMBANG_MIRIP = 0.55    # 0-1, makin kecil makin sensitif
BATAS_DEFAULT = 30     # aksi per platform per hari (peringatan, bukan blokir)
UKURAN_HAL = 10

SKEMA = """
CREATE TABLE IF NOT EXISTS proyek(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  waktu TEXT NOT NULL,
  judul TEXT NOT NULL,
  misi TEXT NOT NULL DEFAULT '',
  video TEXT DEFAULT '',
  caption_file TEXT DEFAULT '',
  suara TEXT DEFAULT '',
  adegan INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS unggah(
  proyek_id INTEGER NOT NULL,
  platform TEXT NOT NULL,
  waktu TEXT NOT NULL,
  PRIMARY KEY(proyek_id, platform));
CREATE TABLE IF NOT EXISTS tugas(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  waktu TEXT NOT NULL,
  platform TEXT NOT NULL,
  url TEXT NOT NULL,
  proyek_id INTEGER,
  aksi_target TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'baru');
CREATE TABLE IF NOT EXISTS aksi(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tugas_id INTEGER NOT NULL,
  jenis TEXT NOT NULL,
  waktu TEXT NOT NULL,
  teks TEXT DEFAULT '',
  bukti TEXT DEFAULT '',
  drive TEXT DEFAULT 'tertunda');
"""


def sekarang():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.executescript(SKEMA)
    if c.execute("PRAGMA user_version").fetchone()[0] < 1:
        impor_lama(c)
        c.execute("PRAGMA user_version = 1")
        c.commit()
    return c


def aman(fn, *a):
    """Jalankan satu menu; error apa pun tidak mematikan program."""
    try:
        return fn(*a)
    except Gagal as e:
        print("\nERROR:", e)
    except (KeyboardInterrupt, EOFError):
        print("\nDibatalkan.")
    except sqlite3.Error as e:
        print("\nERROR database:", e)
    except OSError as e:
        print("\nERROR file:", e)


def urai_caption(teks):
    hasil, kunci = {}, None
    for baris in teks.splitlines():
        m = re.fullmatch(r"=== (.+) ===", baris.strip())
        if m:
            kunci = m.group(1)
            hasil[kunci] = []
        elif kunci:
            hasil[kunci].append(baris)
    return {k: "\n".join(v).strip() for k, v in hasil.items()}


def impor_lama(c):
    """Masukkan video lama di folder hasil ke riwayat (sekali saja)."""
    if not os.path.isdir(HASIL):
        return
    ada = {r[0] for r in c.execute("SELECT video FROM proyek")}
    for f in sorted(os.listdir(HASIL)):
        m = re.fullmatch(r"video_(\d{8})_(\d{6})\.mp4", f)
        v = os.path.join(HASIL, f)
        if not m or v in ada:
            continue
        d, t = m.group(1), m.group(2)
        waktu = f"{d[:4]}-{d[4:6]}-{d[6:]} {t[:2]}:{t[2:4]}:{t[4:]}"
        capf = v[:-4] + "_caption.txt"
        judul = "(video lama) " + f[:-4]
        if os.path.isfile(capf):
            try:
                with open(capf) as fh:
                    ig = urai_caption(fh.read()).get("INSTAGRAM", "")
            except OSError:
                ig = ""
            j = " ".join(ig.split("#")[0].split())[:60]
            if j:
                judul = "(lama) " + j
        c.execute("INSERT INTO proyek(waktu, judul, misi, video, caption_file,"
                  " suara, adegan) VALUES (?,?,?,?,?,?,?)",
                  (waktu, judul, "", v, capf if os.path.isfile(capf) else "",
                   "", 0))
    c.commit()


def judul_dari(misi):
    for b in misi.splitlines():
        b = b.strip()
        if b:
            return b[:70]
    return "(tanpa judul)"


def simpan_proyek(misi, video, capf, suara, jml):
    with closing(db()) as c:
        cur = c.execute(
            "INSERT INTO proyek(waktu, judul, misi, video, caption_file,"
            " suara, adegan) VALUES (?,?,?,?,?,?,?)",
            (sekarang(), judul_dari(misi), misi, video, capf, suara, jml))
        c.commit()
        return cur.lastrowid


# ---------- deteksi proyek mirip ----------
def _token(t):
    return {w for w in re.findall(r"[a-z0-9]+", t.lower()) if len(w) > 2}


def kemiripan(a, b):
    A, B = _token(a), _token(b)
    if not A or not B:
        return 0.0
    return len(A & B) / len(A | B)


def cek_duplikat(misi):
    """Peringatkan jika brief mirip proyek lama; user boleh membatalkan."""
    try:
        with closing(db()) as c:
            baris = c.execute("SELECT id, waktu, judul, misi FROM proyek "
                              "WHERE misi != ''").fetchall()
    except sqlite3.Error:
        return
    cocok = [(kemiripan(misi, r["misi"]), r) for r in baris]
    cocok = sorted((x for x in cocok if x[0] >= AMBANG_MIRIP),
                   key=lambda x: x[0], reverse=True)[:3]
    if not cocok:
        return
    print("\nPERINGATAN: brief ini mirip proyek yang sudah ada:")
    for s, r in cocok:
        print(f"  #{r['id']} ({int(s * 100)}%) {r['waktu'][:10]}  {r['judul'][:50]}")
    if not sys.stdin.isatty():
        print("(mode non-interaktif: tetap dilanjutkan)")
        return
    if input("Tetap buat video baru? (y/N): ").strip().lower() != "y":
        raise Gagal("Dibatalkan. Lihat hasil lama di menu Riwayat Proyek.")


# ---------- menu riwayat proyek ----------
def _terunggah(c, pid):
    return {r["platform"] for r in
            c.execute("SELECT platform FROM unggah WHERE proyek_id=?", (pid,))}


def _baris_proyek(c, r):
    got = _terunggah(c, r["id"])
    tanda = " ".join(SINGKAT[k] for k, _, _ in PLATFORM if k in got) or "-"
    ada = "" if (r["video"] and os.path.isfile(r["video"])) else " [file hilang]"
    return (f"#{r['id']:<3} {r['waktu'][:10]}  {r['judul'][:42]}"
            f"\n      diunggah: {tanda}{ada}")


def tampil_daftar(kata=None, belum=False):
    hal = 0
    while True:
        kond, par = "", []
        if kata:
            kond = "WHERE (judul LIKE ? OR misi LIKE ?)"
            par = [f"%{kata}%", f"%{kata}%"]
        if belum:
            kond += (" AND" if kond else "WHERE") + \
                " id NOT IN (SELECT proyek_id FROM unggah)"
        with closing(db()) as c:
            total = c.execute(f"SELECT COUNT(*) FROM proyek {kond}", par).fetchone()[0]
            rows = c.execute(
                f"SELECT * FROM proyek {kond} ORDER BY id DESC LIMIT ? OFFSET ?",
                par + [UKURAN_HAL, hal * UKURAN_HAL]).fetchall()
            teks = [_baris_proyek(c, r) for r in rows]
        if not rows:
            print("Tidak ada proyek.")
            return
        mulai = hal * UKURAN_HAL + 1
        print(f"\nProyek {mulai}-{mulai + len(rows) - 1} dari {total}")
        print("\n".join(teks))
        j = input("\nKetik ID untuk detail | n = berikut | b = sebelum | Enter = kembali: ").strip().lower()
        if j == "n" and (hal + 1) * UKURAN_HAL < total:
            hal += 1
        elif j == "b" and hal > 0:
            hal -= 1
        elif j.isdigit():
            detail_proyek(int(j))
        elif j == "":
            return


def detail_proyek(pid):
    while True:
        with closing(db()) as c:
            r = c.execute("SELECT * FROM proyek WHERE id=?", (pid,)).fetchone()
            if not r:
                print(f"Proyek #{pid} tidak ditemukan.")
                return
            got = _terunggah(c, pid)
        ada = bool(r["video"]) and os.path.isfile(r["video"])
        print(f"\n=== PROYEK #{r['id']} ===")
        print("Judul   :", r["judul"])
        print("Dibuat  :", r["waktu"])
        print("Video   :", (r["video"] or "-") + ("" if ada else "  (file tidak ada)"))
        print("Diunggah:", " ".join(SINGKAT[k] for k, _, _ in PLATFORM if k in got) or "belum ada")
        if r["misi"]:
            print("Brief   :", r["misi"][:300].replace("\n", " ") + ("..." if len(r["misi"]) > 300 else ""))
        print("\n1. Lihat caption")
        print("2. Tandai / batalkan status unggah per platform")
        print("3. Salin video + caption ke folder Download")
        print("4. Ubah judul")
        print("5. Buat tugas Akun 2 untuk proyek ini")
        print("0. Kembali")
        p = input("Pilih: ").strip()
        if p == "0":
            return
        elif p == "1":
            if r["caption_file"] and os.path.isfile(r["caption_file"]):
                with open(r["caption_file"]) as f:
                    print("\n" + f.read())
            else:
                print("File caption tidak ada.")
        elif p == "2":
            for i, (k, n, _) in enumerate(PLATFORM, 1):
                print(f"  {i}. {n:<12} {'SUDAH' if k in got else 'belum'}")
            j = input("Nomor yang diubah, contoh 1,3 (Enter = batal): ")
            with closing(db()) as c:
                for tok in re.findall(r"\d+", j):
                    i = int(tok)
                    if not 1 <= i <= len(PLATFORM):
                        continue
                    k = PLATFORM[i - 1][0]
                    if k in got:
                        c.execute("DELETE FROM unggah WHERE proyek_id=? AND platform=?", (pid, k))
                    else:
                        c.execute("INSERT OR IGNORE INTO unggah VALUES (?,?,?)", (pid, k, sekarang()))
                c.commit()
        elif p == "3":
            dl = os.path.join(HOME, "storage", "shared", "Download")
            if not os.path.isdir(dl):
                print("Folder Download belum bisa diakses. Jalankan: termux-setup-storage")
            elif not ada:
                print("File video tidak ada.")
            else:
                shutil.copy(r["video"], dl)
                if r["caption_file"] and os.path.isfile(r["caption_file"]):
                    shutil.copy(r["caption_file"], dl)
                print("Disalin ke folder Download.")
        elif p == "4":
            baru = input("Judul baru (Enter = batal): ").strip()
            if baru:
                with closing(db()) as c:
                    c.execute("UPDATE proyek SET judul=? WHERE id=?", (baru[:70], pid))
                    c.commit()
        elif p == "5":
            tambah_tugas(pid)


def menu_riwayat():
    while True:
        with closing(db()) as c:
            n = c.execute("SELECT COUNT(*) FROM proyek").fetchone()[0]
            b = c.execute("SELECT COUNT(*) FROM proyek WHERE id NOT IN "
                          "(SELECT proyek_id FROM unggah)").fetchone()[0]
        print("\n=== RIWAYAT PROYEK ===")
        print(f"Total: {n} proyek | belum ditandai diunggah: {b}")
        print("1. Daftar terbaru")
        print("2. Cari (kata kunci)")
        print("3. Lihat detail (ketik ID)")
        print("4. Yang belum diunggah ke platform mana pun")
        print("0. Kembali")
        p = input("Pilih: ").strip()
        if p == "0":
            return
        elif p == "1":
            aman(tampil_daftar)
        elif p == "2":
            k = input("Kata kunci: ").strip()
            if k:
                aman(tampil_daftar, k)
        elif p == "3":
            j = input("ID proyek: ").strip()
            if j.isdigit():
                aman(detail_proyek, int(j))
        elif p == "4":
            aman(tampil_daftar, None, True)


# ---------- akun 2: tugas, bukti, drive ----------
def bukti_root():
    dl = os.path.join(HOME, "storage", "shared", "Download")
    return os.path.join(dl if os.path.isdir(dl) else BASE, "Bukti-Misi")


def folder_ss():
    sh = os.path.join(HOME, "storage", "shared")
    cand = [load_conf().get("folder_ss")]
    for p in (("DCIM", "Screenshots"), ("Pictures", "Screenshots"),
              ("Pictures", "Screenshot"), ("DCIM", "Screenshot"),
              ("Screenshots",)):
        cand.append(os.path.join(sh, *p))
    return [d for d in cand if d and os.path.isdir(d)]


def ss_terbaru(setelah):
    terbaik = None
    for d in folder_ss():
        for f in os.listdir(d):
            if not f.lower().endswith(IMG_EXT):
                continue
            p = os.path.join(d, f)
            try:
                m = os.path.getmtime(p)
            except OSError:
                continue
            if m > setelah and (terbaik is None or m > terbaik[0]):
                terbaik = (m, p)
    return terbaik


def simpan_bukti(src, platform, jenis, tid):
    folder = os.path.join(bukti_root(), time.strftime("%Y-%m-%d"), platform)
    os.makedirs(folder, exist_ok=True)
    nama = (time.strftime("%Y%m%d_%H%M%S") + f"_{platform}_{jenis}_t{tid}"
            + os.path.splitext(src)[1].lower())
    dst = os.path.join(folder, nama)
    shutil.copy2(src, dst)
    return dst


def ambil_bukti(platform, jenis, tid, setelah):
    """Cari screenshot terbaru, simpan sebagai bukti. Return (path, waktu_ss)."""
    if not folder_ss():
        p = os.path.expanduser(input(
            "Folder screenshot tidak ditemukan. Ketik path folder (Enter = lewati): ").strip())
        if p and os.path.isdir(p):
            conf = load_conf()
            conf["folder_ss"] = p
            save_conf(conf)
        else:
            return "", setelah
    while True:
        print("  Ambil screenshot bukti (power + volume bawah), lalu Enter. (s = tanpa bukti)")
        if input("  > ").strip().lower() == "s":
            return "", setelah
        hit = ss_terbaru(setelah)
        if hit:
            m, p = hit
            dst = simpan_bukti(p, platform, jenis, tid)
            print("  Bukti tersimpan:", os.path.relpath(dst, bukti_root()))
            return dst, m
        print("  Screenshot baru belum terdeteksi. Coba lagi.")


def unggah_drive(path, rel):
    remote = load_conf().get("drive_remote", "").rstrip("/")
    if not remote or not shutil.which("rclone"):
        return False
    try:
        run(["rclone", "copyto", path, f"{remote}/{rel}"])
        return True
    except Gagal as e:
        print("  Unggah Drive gagal:", str(e).strip().splitlines()[-1][:150])
        return False


def unggah_bukti(path):
    rel = os.path.relpath(path, bukti_root())
    ok = unggah_drive(path, rel)
    if ok:
        with closing(db()) as c:
            c.execute("UPDATE aksi SET drive='terunggah' WHERE bukti=?", (path,))
            c.commit()
        print("  Terunggah ke Drive.")
    return ok


def buka_url(url):
    for cmd in (["termux-open-url", url],
                ["am", "start", "-a", "android.intent.action.VIEW", "-d", url]):
        if shutil.which(cmd[0]):
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode == 0:
                print("Membuka postingan di aplikasi...")
                return
    print("Buka link ini secara manual:", url)


def normalisasi_url(s):
    s = s.strip()
    if not s or " " in s:
        return None
    if not re.match(r"https?://", s, re.I):
        if "." not in s:
            return None
        s = "https://" + s
    return s


def deteksi_platform(url):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    for d, k in DOMAIN:
        if host == d or host.endswith("." + d):
            return k
    return None


def pilih_platform(url):
    print(f"  Platform tidak dikenali untuk: {url[:60]}")
    for i, (_, n, _) in enumerate(PLATFORM, 1):
        print(f"  {i}. {n}")
    while True:
        j = input("  Pilih platform: ").strip()
        if j.isdigit() and 1 <= int(j) <= len(PLATFORM):
            return PLATFORM[int(j) - 1][0]


def tambah_tugas(proyek_id=None):
    print("Tempel link postingan, satu per baris. Baris kosong = selesai.")
    urls = []
    while True:
        s = input("Link: ").strip()
        if not s:
            break
        urls.append(s)
    if not urls:
        print("Tidak ada link.")
        return
    print("Aksi: 1. like   2. komentar   3. share   (Enter = semua)")
    nomor = {int(x) for x in re.findall(r"[123]", input("Pilih (contoh 1,3): "))}
    target = [a for i, a in enumerate(AKSI, 1) if i in nomor] or list(AKSI)
    if proyek_id is None:
        pj = input("ID proyek terkait di Riwayat (Enter = tanpa): ").strip()
        proyek_id = int(pj) if pj.isdigit() else None
    n = 0
    with closing(db()) as c:
        if proyek_id and not c.execute("SELECT 1 FROM proyek WHERE id=?", (proyek_id,)).fetchone():
            print(f"Proyek #{proyek_id} tidak ada, tugas dibuat tanpa tautan proyek.")
            proyek_id = None
        for s in urls:
            u = normalisasi_url(s)
            if not u:
                print("  dilewati (bukan link):", s[:40])
                continue
            dup = c.execute("SELECT id, status FROM tugas WHERE url=?", (u,)).fetchone()
            if dup:
                print(f"  sudah ada sebagai tugas #{dup['id']} ({dup['status']}), dilewati.")
                continue
            pf = deteksi_platform(u) or pilih_platform(u)
            c.execute("INSERT INTO tugas(waktu, platform, url, proyek_id, aksi_target)"
                      " VALUES (?,?,?,?,?)",
                      (sekarang(), pf, u, proyek_id, ",".join(target)))
            n += 1
        c.commit()
    print(f"{n} tugas ditambahkan ({', '.join(target)}).")


def _aksi_selesai(c, tid):
    return {r["jenis"] for r in c.execute("SELECT jenis FROM aksi WHERE tugas_id=?", (tid,))}


def daftar_tugas(semua=False, limit=20):
    with closing(db()) as c:
        if semua:
            rows = c.execute("SELECT * FROM tugas ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        else:
            rows = c.execute("SELECT * FROM tugas WHERE status != 'selesai' "
                             "ORDER BY id ASC LIMIT ?", (limit,)).fetchall()
        if not rows:
            print("Tidak ada tugas." if semua else "Tidak ada tugas yang menunggu.")
            return rows
        print("\nSemua tugas (terbaru)" if semua else "\nTugas menunggu (tertua dulu)")
        for r in rows:
            sdh = _aksi_selesai(c, r["id"])
            ket = " ".join(f"{a}:{'ya' if a in sdh else '-'}" for a in r["aksi_target"].split(","))
            p = f" (proyek #{r['proyek_id']})" if r["proyek_id"] else ""
            print(f"#{r['id']:<3} [{SINGKAT.get(r['platform'], r['platform'])}] {r['status']:<7} {ket}{p}")
            print(f"      {r['url'][:60]}")
    return rows


def hitung_hari(c, platform):
    return c.execute(
        "SELECT COUNT(*) FROM aksi a JOIN tugas t ON t.id=a.tugas_id "
        "WHERE t.platform=? AND substr(a.waktu,1,10)=?",
        (platform, time.strftime("%Y-%m-%d"))).fetchone()[0]


def proses_tugas(tid):
    with closing(db()) as c:
        t = c.execute("SELECT * FROM tugas WHERE id=?", (tid,)).fetchone()
        if not t:
            raise Gagal(f"Tugas #{tid} tidak ada.")
        sudah = _aksi_selesai(c, tid)
        hari_ini = hitung_hari(c, t["platform"])
    target = [a for a in t["aksi_target"].split(",") if a]
    sisa = [a for a in target if a not in sudah]
    print(f"\nTugas #{tid} [{NAMA_PLATFORM.get(t['platform'], t['platform'])}] {t['url']}")
    if not sisa:
        print("Semua aksi tugas ini sudah tercatat.")
        _set_status(tid)
        return
    batas = load_conf().get("batas_harian", BATAS_DEFAULT)
    if hari_ini >= batas:
        print(f"PERINGATAN: hari ini sudah {hari_ini} aksi di platform ini (batas {batas}).")
        print("Aktivitas berlebihan bisa memicu pembatasan akun.")
        if input("Tetap lanjut? (y/N): ").strip().lower() != "y":
            return
    buka_url(t["url"])
    print("Pastikan aplikasi sedang login sebagai AKUN 2.")
    setelah = time.time() - 1
    for a in sisa:
        print(f"\n--- {a.upper()} ---")
        if a == "komentar":
            j = input("Tulis/tempel komentar yang Anda kirim, lalu Enter (s=lewati, k=keluar): ")
        else:
            j = input(f"Lakukan {a} di aplikasi, lalu Enter untuk konfirmasi (s=lewati, k=keluar): ")
        kode = j.strip().lower()
        if kode == "k":
            break
        if kode == "s":
            continue
        teks = j.strip() if a == "komentar" else ""
        bukti, setelah = ambil_bukti(t["platform"], a, tid, setelah)
        with closing(db()) as c:
            c.execute("INSERT INTO aksi(tugas_id, jenis, waktu, teks, bukti, drive)"
                      " VALUES (?,?,?,?,?,?)",
                      (tid, a, sekarang(), teks, bukti, "tertunda" if bukti else "-"))
            c.commit()
        if bukti:
            unggah_bukti(bukti)
    _set_status(tid)


def _set_status(tid):
    with closing(db()) as c:
        t = c.execute("SELECT aksi_target FROM tugas WHERE id=?", (tid,)).fetchone()
        sdh = _aksi_selesai(c, tid)
        target = [a for a in t["aksi_target"].split(",") if a]
        if all(a in sdh for a in target):
            st = "selesai"
        elif sdh:
            st = "proses"
        else:
            st = "baru"
        c.execute("UPDATE tugas SET status=? WHERE id=?", (st, tid))
        c.commit()
    print(f"Status tugas #{tid}: {st}")


def kerjakan_tugas():
    while True:
        rows = daftar_tugas()
        if not rows:
            return
        j = input("\nID tugas (Enter = tertua, 0 = kembali): ").strip()
        if j == "0":
            return
        if j and not j.isdigit():
            print("ID tidak valid.")
            continue
        proses_tugas(int(j) if j else rows[0]["id"])
        if input("\nLanjut ke tugas berikutnya? (Y/n): ").strip().lower() == "n":
            return


def hapus_tugas():
    rows = daftar_tugas(semua=True)
    if not rows:
        return
    j = input("\nID tugas yang dihapus (Enter = batal): ").strip()
    if not j.isdigit():
        return
    if input(f"Hapus tugas #{j} beserta catatan aksinya? File bukti tidak dihapus. (y/N): ").strip().lower() != "y":
        return
    with closing(db()) as c:
        c.execute("DELETE FROM aksi WHERE tugas_id=?", (int(j),))
        c.execute("DELETE FROM tugas WHERE id=?", (int(j),))
        c.commit()
    print("Dihapus.")


def unggah_tertunda():
    with closing(db()) as c:
        rows = c.execute("SELECT bukti FROM aksi WHERE drive='tertunda' AND bukti != ''").fetchall()
    if not rows:
        print("Tidak ada bukti yang menunggu diunggah.")
        return
    if not load_conf().get("drive_remote"):
        raise Gagal("Tujuan Drive belum diatur. Buka Pengaturan > Tujuan Drive.")
    if not shutil.which("rclone"):
        raise Gagal("rclone belum terpasang. Jalankan: pkg install rclone")
    ok = 0
    for r in rows:
        if not os.path.isfile(r["bukti"]):
            print("  File hilang:", r["bukti"])
            continue
        ok += unggah_bukti(r["bukti"])
    print(f"Selesai: {ok}/{len(rows)} bukti terunggah.")


def buat_laporan():
    hari = time.strftime("%Y-%m-%d")
    a = input(f"Tanggal awal [{hari}]: ").strip() or hari
    b = input(f"Tanggal akhir [{a}]: ").strip() or a
    try:
        time.strptime(a, "%Y-%m-%d")
        time.strptime(b, "%Y-%m-%d")
    except ValueError:
        raise Gagal("Format tanggal harus YYYY-MM-DD, contoh 2026-12-11.")
    with closing(db()) as c:
        rows = c.execute(
            "SELECT a.waktu, t.platform, a.jenis, t.url, a.teks, a.bukti, a.drive,"
            " t.proyek_id FROM aksi a JOIN tugas t ON t.id=a.tugas_id "
            "WHERE substr(a.waktu,1,10) BETWEEN ? AND ? ORDER BY a.waktu", (a, b)).fetchall()
    if not rows:
        print("Tidak ada aksi pada rentang itu.")
        return
    folder = os.path.join(bukti_root(), "laporan")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"laporan_{a}_{b}.csv")
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["waktu", "platform", "aksi", "link_postingan", "komentar",
                    "file_bukti", "status_drive", "proyek_id"])
        for r in rows:
            w.writerow([r["waktu"], r["platform"], r["jenis"], r["url"], r["teks"],
                        os.path.basename(r["bukti"]), r["drive"], r["proyek_id"] or ""])
    ringkas = {}
    for r in rows:
        k = (SINGKAT.get(r["platform"], r["platform"]), r["jenis"])
        ringkas[k] = ringkas.get(k, 0) + 1
    print(f"\nRekap {a} s/d {b}: {len(rows)} aksi")
    for (p, j), n in sorted(ringkas.items()):
        print(f"  {p:<3} {j:<9} {n}")
    print("Laporan:", path)
    if unggah_drive(path, f"laporan/laporan_{a}_{b}.csv"):
        print("Laporan juga terunggah ke Drive.")


def atur_drive():
    print("Format: namaremote:Folder   contoh: gdrive:Bukti-Misi")
    if not shutil.which("rclone"):
        print("rclone belum terpasang. Jalankan: pkg install rclone, lalu: rclone config")
    v = input("Tujuan Drive (Enter = batal): ").strip()
    if not v:
        return
    if ":" not in v:
        raise Gagal("Format salah. Contoh: gdrive:Bukti-Misi")
    if shutil.which("rclone"):
        print("Menguji koneksi...")
        run(["rclone", "mkdir", v])
    conf = load_conf()
    conf["drive_remote"] = v
    save_conf(conf)
    print("Tujuan Drive disimpan.")


def menu_pengaturan():
    while True:
        conf = load_conf()
        print("\n=== PENGATURAN AKUN 2 ===")
        print("1. Tujuan Drive:", conf.get("drive_remote", "(belum diatur)"))
        print("2. Folder screenshot:", ", ".join(folder_ss()) or "(tidak ditemukan)")
        print("3. Batas peringatan harian per platform:", conf.get("batas_harian", BATAS_DEFAULT))
        print("0. Kembali")
        p = input("Pilih: ").strip()
        if p == "0":
            return
        elif p == "1":
            aman(atur_drive)
        elif p == "2":
            d = os.path.expanduser(input("Path folder screenshot (Enter = batal): ").strip())
            if d and os.path.isdir(d):
                conf["folder_ss"] = d
                save_conf(conf)
            elif d:
                print("Folder tidak ditemukan.")
        elif p == "3":
            n = input("Batas baru (angka): ").strip()
            if n.isdigit() and int(n) > 0:
                conf["batas_harian"] = int(n)
                save_conf(conf)


def menu_akun2():
    while True:
        with closing(db()) as c:
            hari = c.execute("SELECT COUNT(*) FROM aksi WHERE substr(waktu,1,10)=?",
                             (time.strftime("%Y-%m-%d"),)).fetchone()[0]
            tunggu = c.execute("SELECT COUNT(*) FROM tugas WHERE status != 'selesai'").fetchone()[0]
            tertunda = c.execute("SELECT COUNT(*) FROM aksi WHERE drive='tertunda'").fetchone()[0]
        print("\n=== AKUN 2 : ENGAGEMENT & BUKTI ===")
        print(f"Hari ini: {hari} aksi | Tugas menunggu: {tunggu} | Bukti belum ke Drive: {tertunda}")
        print("1. Tambah tugas (tempel link postingan)")
        print("2. Kerjakan tugas")
        print("3. Daftar semua tugas")
        print("4. Unggah bukti tertunda ke Drive")
        print("5. Buat laporan (CSV)")
        print("6. Pengaturan (Drive, folder screenshot, batas harian)")
        print("7. Hapus tugas")
        print("0. Kembali")
        p = input("Pilih: ").strip()
        if p == "0":
            return
        elif p == "1":
            aman(tambah_tugas)
        elif p == "2":
            aman(kerjakan_tugas)
        elif p == "3":
            aman(daftar_tugas, True)
        elif p == "4":
            aman(unggah_tertunda)
        elif p == "5":
            aman(buat_laporan)
        elif p == "6":
            menu_pengaturan()
        elif p == "7":
            aman(hapus_tugas)


def menu_utama():
    while True:
        try:
            with closing(db()) as c:
                n = c.execute("SELECT COUNT(*) FROM proyek").fetchone()[0]
                tunggu = c.execute("SELECT COUNT(*) FROM tugas WHERE status != 'selesai'").fetchone()[0]
        except sqlite3.Error:
            n = tunggu = 0
        print("\n=== AGEN MISI ===")
        print(f"Proyek tercatat: {n} | Tugas akun 2 menunggu: {tunggu}")
        print("1. AKUN 1 : produksi video & caption (upload)")
        print("2. AKUN 2 : engagement & bukti laporan")
        print("3. Riwayat proyek")
        print("0. Keluar")
        try:
            p = input("Pilih: ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return
        if p == "0":
            return
        elif p == "1":
            menu_akun1()
        elif p == "2":
            aman(menu_akun2)
        elif p == "3":
            aman(menu_riwayat)


# ---------- menu interaktif ----------
def baca_misi():
    print("Tempel teks misi. Setelah itu ketik SELESAI di baris baru, lalu Enter.")
    baris = []
    while True:
        try:
            s = input()
        except EOFError:
            break
        if s.strip().lower() == "selesai":
            break
        baris.append(s)
    return "\n".join(baris).strip()


def menu_akun1():
    while True:
        conf = load_conf()
        suara = conf.get("suara", SUARA["1"])
        print("\n=== AKUN 1 : PRODUKSI VIDEO & CAPTION ===")
        print(f"Bahan: {len(daftar_bahan())} file | Suara: {suara}")
        print("1. Ganti bahan dari link Google Drive (bahan lama dihapus)")
        print("2. Buat video (tempel teks misi)")
        print("3. Buat video dari file teks")
        print("4. Lihat daftar bahan")
        print("5. Ganti suara narasi")
        print("6. Ganti API key Gemini")
        print(f"7. Subtitle: {'ON' if conf.get('subtitle', True) else 'OFF'} (ketuk untuk ganti)")
        print("8. Riwayat proyek")
        print("0. Kembali")
        try:
            p = input("Pilih: ").strip()
            if p == "0":
                return
            elif p == "1":
                url = input("Tempel link folder Drive: ").strip()
                if url:
                    ganti_bahan(url)
            elif p == "2":
                misi = baca_misi()
                if misi:
                    buat_video(misi, suara)
            elif p == "3":
                path = os.path.expanduser(input("Lokasi file teks: ").strip())
                with open(path) as f:
                    buat_video(f.read(), suara)
            elif p == "4":
                for b in daftar_bahan():
                    print(" -", os.path.relpath(b, BAHAN))
            elif p == "5":
                print("1. Ardi (pria)   2. Gadis (wanita)")
                s = SUARA.get(input("Pilih: ").strip())
                if s:
                    conf["suara"] = s
                    save_conf(conf)
                    print("Suara diganti.")
            elif p == "6":
                ubah_key()
                print("API key diperbarui.")
            elif p == "7":
                conf["subtitle"] = not conf.get("subtitle", True)
                save_conf(conf)
                print("Subtitle:", "ON" if conf["subtitle"] else "OFF")
            elif p == "8":
                menu_riwayat()
        except Gagal as e:
            print("\nERROR:", e)
        except sqlite3.Error as e:
            print("\nERROR database:", e)
        except (FileNotFoundError, KeyboardInterrupt, EOFError) as e:
            print("\nDibatalkan." if not isinstance(e, FileNotFoundError)
                  else "\nFile tidak ditemukan.")


def main():
    ap = argparse.ArgumentParser(prog="misi")
    ap.add_argument("teks", nargs="*", help="teks misi")
    ap.add_argument("-f", "--file", help="baca misi dari file teks")
    ap.add_argument("--drive", help="ganti bahan dari folder Google Drive")
    ap.add_argument("--suara", default=None)
    a = ap.parse_args()
    suara = a.suara or load_conf().get("suara", SUARA["1"])
    try:
        if not (a.teks or a.file or a.drive):
            menu_utama()
            return
        if a.drive:
            ganti_bahan(a.drive)
        misi = " ".join(a.teks)
        if a.file:
            with open(os.path.expanduser(a.file)) as f:
                misi = f.read()
        if misi.strip():
            buat_video(misi, suara)
    except Gagal as e:
        print("\nERROR:", e)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nDibatalkan.")


if __name__ == "__main__":
    main()

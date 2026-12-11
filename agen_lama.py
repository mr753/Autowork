#!/usr/bin/env python3
import os, sys, json, subprocess, argparse, urllib.request, urllib.error
import shutil, time, textwrap

HOME = os.path.expanduser("~")
BASE = os.path.join(HOME, "misi")
BAHAN = os.path.join(BASE, "bahan")
BAHAN_BARU = os.path.join(BASE, "bahan_baru")
MUSIK = os.path.join(BASE, "musik")
HASIL = os.path.join(BASE, "hasil")
TMP = os.path.join(BASE, "tmp")
CONF = os.path.join(HOME, ".misi", "config.json")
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
    '{"adegan":["narasi 1","narasi 2"],"caption":"maksimal 2 kalimat",'
    '"hashtag":["#a","#b"]}. Hashtag maksimal 5 dan sertakan hashtag '
    "wajib jika disebut di brief."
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

    cap = n.get("caption", "") + "\n" + " ".join(n.get("hashtag", []))
    capf = os.path.join(HASIL, nama + "_caption.txt")
    with open(capf, "w") as f:
        f.write(cap)

    print("4/4 Menyimpan...")
    dl = os.path.join(HOME, "storage", "shared", "Download")
    if os.path.isdir(dl):
        shutil.copy(out, os.path.join(dl, nama + ".mp4"))
        shutil.copy(capf, os.path.join(dl, nama + "_caption.txt"))
        print("Salinan ada di folder Download.")
    print("\nSELESAI:", out)
    print("\nCaption:\n" + cap)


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


def menu():
    while True:
        conf = load_conf()
        suara = conf.get("suara", SUARA["1"])
        print("\n=== AGEN VIDEO MISI ===")
        print(f"Bahan: {len(daftar_bahan())} file | Suara: {suara}")
        print("1. Ganti bahan dari link Google Drive (bahan lama dihapus)")
        print("2. Buat video (tempel teks misi)")
        print("3. Buat video dari file teks")
        print("4. Lihat daftar bahan")
        print("5. Ganti suara narasi")
        print("6. Ganti API key Gemini")
        print(f"7. Subtitle: {'ON' if conf.get('subtitle', True) else 'OFF'} (ketuk untuk ganti)")
        print("0. Keluar")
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
        except Gagal as e:
            print("\nERROR:", e)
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
            menu()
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

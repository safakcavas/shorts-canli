"""Shorts canli izlenme toplayici (GitHub Actions'ta calisir).

Her calismada 3 kanalin herkese acik video izlenmelerini ceker, onceki sifreli
gecmisi cozer, yeni olcumu ekler, yeniden sifreler ve data/data.enc olarak yazar.
Depoda hicbir zaman acik veri durmaz.
"""
import base64, json, os, sys, time, urllib.parse, urllib.request
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

CHANNELS = [
    {"key": "onetiny", "name": "One Tiny Detail", "id": "UCRXX5xFVfrkljxiB0o07XKg", "secret": "RT_ONETINY"},
    {"key": "floor47", "name": "Floor 47", "id": "UCkROOI0GTm_Q17213GWcz7Q", "secret": "RT_FLOOR47"},
    {"key": "schatten", "name": "Schattenmärchen", "id": "UCNrtVc6DweBvJYMXHI6I13A", "secret": "RT_SCHATTEN"},
]
OUT = sys.argv[1] if len(sys.argv) > 1 else "data/data.enc"
ITER = 200_000
HOUR = 3600


def env(name):
    v = os.environ.get(name, "").strip()
    if not v:
        sys.exit(f"Eksik secret: {name}")
    return v


def key_for(password, salt):
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITER).derive(password.encode())


def decrypt(blob, password):
    salt, iv, ct = (base64.b64decode(blob[k]) for k in ("salt", "iv", "ct"))
    return json.loads(AESGCM(key_for(password, salt)).decrypt(iv, ct, None))


def encrypt(obj, password):
    salt, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(key_for(password, salt)).encrypt(iv, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), None)
    b = lambda x: base64.b64encode(x).decode()
    return {"v": 1, "iter": ITER, "salt": b(salt), "iv": b(iv), "ct": b(ct)}


def get(url, token):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    return json.load(urllib.request.urlopen(req, timeout=30))


def access_token(refresh):
    data = urllib.parse.urlencode({"client_id": env("YT_CLIENT_ID"), "client_secret": env("YT_CLIENT_SECRET"),
                                   "refresh_token": refresh, "grant_type": "refresh_token"}).encode()
    return json.load(urllib.request.urlopen("https://oauth2.googleapis.com/token", data, timeout=30))["access_token"]


def channel_videos(ch):
    tok = access_token(env(ch["secret"]))
    info = get("https://www.googleapis.com/youtube/v3/channels?part=contentDetails,statistics&mine=true", tok)["items"][0]
    if info["id"] != ch["id"]:
        raise RuntimeError(f"{ch['name']}: token baska kanala ait")
    uploads = info["contentDetails"]["relatedPlaylists"]["uploads"]
    ids, page = [], ""
    while True:
        q = {"part": "contentDetails", "playlistId": uploads, "maxResults": 50}
        if page:
            q["pageToken"] = page
        r = get("https://www.googleapis.com/youtube/v3/playlistItems?" + urllib.parse.urlencode(q), tok)
        ids += [i["contentDetails"]["videoId"] for i in r.get("items", [])]
        page = r.get("nextPageToken")
        if not page:
            break
    videos = {}
    for i in range(0, len(ids), 50):
        q = {"part": "statistics,snippet,status", "id": ",".join(ids[i:i + 50])}
        for v in get("https://www.googleapis.com/youtube/v3/videos?" + urllib.parse.urlencode(q), tok).get("items", []):
            if v["status"].get("privacyStatus") != "public":
                continue
            st = v["statistics"]
            videos[v["id"]] = {"t": v["snippet"]["title"], "p": v["snippet"]["publishedAt"],
                               "v": int(st.get("viewCount", 0)), "l": int(st.get("likeCount", 0)),
                               "c": int(st.get("commentCount", 0))}
    return videos, int(info["statistics"].get("subscriberCount", 0))


def analytics(ch):
    """Son 28 gunun YouTube Analytics ozeti (veri 1-2 gun geriden gelir)."""
    import datetime
    tok = access_token(env(ch["secret"]))
    end = datetime.date.today()
    start = end - datetime.timedelta(days=28)
    base = {"ids": "channel==MINE", "startDate": str(start), "endDate": str(end)}

    def rep(**q):
        r = get("https://youtubeanalytics.googleapis.com/v2/reports?" + urllib.parse.urlencode({**base, **q}), tok)
        cols = [c["name"] for c in r.get("columnHeaders", [])]
        return [dict(zip(cols, row)) for row in r.get("rows", []) or []]

    tot = rep(metrics="views,likes,comments,subscribersGained,subscribersLost,estimatedMinutesWatched,averageViewPercentage")
    return {"from": str(start), "to": str(end),
            "total": tot[0] if tot else {},
            "daily": [[d["day"], d["views"]] for d in rep(dimensions="day", metrics="views", sort="day")],
            "countries": [[d["country"], d["views"]] for d in rep(dimensions="country", metrics="views", sort="-views", maxResults=10)],
            "at": int(time.time())}


def thin(points, now):
    """Son 49 saat: tum noktalar. Daha eskisi: saatte bir nokta, 30 gune kadar."""
    keep, seen = [], set()
    for p in points:
        age = now - p["at"]
        if age <= 49 * HOUR:
            keep.append(p)
        elif age <= 30 * 24 * HOUR:
            b = p["at"] // HOUR
            if b not in seen:
                seen.add(b)
                keep.append(p)
    return keep


def main():
    password = env("PAGE_PASSWORD")
    state = {"channels": {}, "points": []}
    if os.path.exists(OUT):
        try:
            state = decrypt(json.load(open(OUT)), password)
        except Exception as e:  # sifre degistiyse gecmis sifirdan baslar
            print("Onceki veri cozulemedi, sifirdan baslaniyor:", type(e).__name__)
    now = int(time.time())
    point = {"at": now, "c": {}}
    for ch in CHANNELS:
        try:
            videos, subs = channel_videos(ch)
        except Exception as e:
            print(ch["name"], "HATA:", e)
            continue
        meta = state["channels"].setdefault(ch["key"], {"name": ch["name"], "titles": {}})
        meta["name"], meta["subs"] = ch["name"], subs
        for vid, v in videos.items():
            meta["titles"][vid] = [v["t"], v["p"]]
        meta["stats"] = {vid: [v["l"], v["c"]] for vid, v in videos.items()}
        point["c"][ch["key"]] = {vid: v["v"] for vid, v in videos.items()}
        if now - meta.get("analytics", {}).get("at", 0) >= HOUR:
            try:
                meta["analytics"] = analytics(ch)
            except Exception as e:
                print(ch["name"], "Analytics HATA:", e)
        print(ch["name"], len(videos), "video,", sum(v["v"] for v in videos.values()), "izlenme")
    if not point["c"]:
        sys.exit("Hicbir kanal okunamadi")
    state["points"] = thin(state["points"] + [point], now)
    state["updated"] = now
    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    json.dump(encrypt(state, password), open(OUT, "w"))
    print("Yazildi:", OUT, len(state["points"]), "nokta")


if __name__ == "__main__":
    main()

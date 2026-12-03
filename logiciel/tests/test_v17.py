"""Version 1.7 : choix de la caméra sur le téléphone, numéros de version. Lancer : python tests/test_v17.py
(le fil d'événements du plein écran et l'annonce de mise à jour sont essayés dans test_multicam.py)"""
import http.client
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
from PIL import Image

import broutille_cam as m
import web

ok = 0


def verifier(nom, condition, detail=""):
    global ok
    print(("OK   " if condition else "ÉCHEC") + f" {nom} {detail}")
    if not condition:
        raise SystemExit(1)
    ok += 1


d = Path(tempfile.mkdtemp(prefix="broutille_v17_"))
r = m.Registre(d, descripteur=object())
images = {"c1": np.full((360, 640, 3), (0, 0, 200), np.uint8),      # rouge (BGR)
          "c2": np.full((360, 640, 3), (0, 200, 0), np.uint8)}       # vert
actives = {"c1", "c2"}
cams = lambda: [{"id": "c1", "nom": "Mangeoire", "active": "c1" in actives, "presence": 2, "figee": False},
                {"id": "c2", "nom": "Abri <b>", "active": "c2" in actives, "presence": 1, "figee": True}]


def source(ident=None):
    ident = ident or "c1"
    return (images[ident], {"presence": 0, "pistes": []}) if ident in actives else None


s = web.Serveur(r, lambda: d, source, "123456", port=0, hote="127.0.0.1", cameras=cams).demarrer()
COOKIE = {"Cookie": f"broutille={s.jeton}"}


def req(chemin):
    c = http.client.HTTPConnection("127.0.0.1", s.port, timeout=10)
    c.request("GET", chemin, headers=COOKIE)
    rep = c.getresponse()
    corps = rep.read()
    c.close()
    return rep.status, corps


def couleur(corps):
    return Image.open(io.BytesIO(corps)).convert("RGB").getpixel((100, 100))


st, corps = req("/api/etat")
e = json.loads(corps)
verifier("caméras dans l'état, présence totale", st == 200 and [c["id"] for c in e["cameras"]] == ["c1", "c2"]
         and e["presence"] == 3 and e["surveillance"] and e["cameras"][1]["figee"], e.get("cameras"))
r1, v1 = couleur(req("/image.jpg?cam=c1")[1])[:2]
r2, v2 = couleur(req("/image.jpg?cam=c2")[1])[:2]
verifier("image de la caméra demandée", r1 > 150 > v1 and v2 > 150 > r2, (r1, v1, r2, v2))
rd, vd = couleur(req("/image.jpg")[1])[:2]
ri, vi = couleur(req("/image.jpg?cam=../../x")[1])[:2]
verifier("sans caméra, ou caméra inconnue : celle du PC", rd > 150 > vd and ri > 150 > vi)
actives.discard("c2")
__import__("time").sleep(0.3)          # l'image encodée est partagée 0,15 s entre spectateurs
st, corps = req("/image.jpg?cam=c2")
px = couleur(corps)
verifier("caméra arrêtée : image d'attente, pas celle d'une autre", st == 200 and max(px) < 80, px)
e = json.loads(req("/api/etat")[1])
verifier("présence : caméras actives seulement", e["presence"] == 2 and not e["cameras"][1]["active"])
st, page = req("/")
verifier("page : nom de caméra jamais injecté en HTML", st == 200 and b"Abri <b>" not in page and b'id="cams"' in page)
s.arreter()

s0 = web.Serveur(r, lambda: d, lambda: None, "123456", port=0, hote="127.0.0.1").demarrer()
c = http.client.HTTPConnection("127.0.0.1", s0.port, timeout=10)
c.request("GET", "/api/etat", headers={"Cookie": f"broutille={s0.jeton}"})
e = json.loads(c.getresponse().read())
verifier("ancien appel sans caméras : toujours valable", e["cameras"] == [] and e["presence"] == 0 and not e["surveillance"])
s0.arreter()

import broutille_app as A
verifier("numéros de version comparés comme des nombres",
         A.version_tuple("v1.10.2") > A.version_tuple("1.9.9") > A.version_tuple(A.VERSION) >= (1, 7, 0)
         and A.version_tuple("pas une version") == ())
print(f"\n{ok} vérifications réussies")

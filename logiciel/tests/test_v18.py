"""Version 1.8 : visites réunies entre deux caméras, photo jointe aux alertes, météo du jardin.
Lancer : python tests/test_v18.py   (aucun accès à Internet : faux serveurs sur 127.0.0.1)"""
import base64
import json
import sys
import tempfile
import threading
from email.header import decode_header
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np

import alertes
import broutille_cam as m
import meteo

ok = 0


def verifier(nom, condition, detail=""):
    global ok
    print(("OK   " if condition else "ÉCHEC") + f" {nom} {detail}")
    if not condition:
        raise SystemExit(1)
    ok += 1


def visite(ident, heure, duree, cle, camera, **plus):
    return {"id_visite": ident, "date": "2026-12-03", "heure": heure, "duree_s": str(duree), "individu": "Zoé" if cle == "t1" else "Léon" if cle else m.INCONNUE,
            "espece": "Tortue radiée", "confiance": "0.80", "video": f"{ident}.mp4", "photo": f"{ident}_photo.jpg",
            "source": "image", "id_individu": cle, "camera": camera, **plus}


# ---------------------------------------------------------------- visites réunies
d = Path(tempfile.mkdtemp(prefix="broutille_v18_"))
m.ajouter_ligne(d, visite("a", "10:00:00", 120, "t1", "Mangeoire", temperature="24.5"))
m.ajouter_ligne(d, visite("b", "10:00:40", 300, "t1", "Abri"))            # même tortue, autre caméra, en même temps
reunie = m.fusionner_doublon(d, "b")
lignes = m.lire_journal(d)
verifier("même tortue sur deux caméras : une seule visite", len(lignes) == 1 and reunie["id_visite"] == "a"
         and lignes[0]["heure"] == "10:00:00" and lignes[0]["duree_s"] == "340" and lignes[0]["camera"] == "Mangeoire + Abri"
         and lignes[0]["video"] == "b.mp4" and lignes[0]["temperature"] == "24.5", lignes)
m.ajouter_ligne(d, visite("c", "10:06:05", 60, "t1", "Bassin"))           # 3e caméra, 25 s après la fin : même repas
verifier("troisième caméra réunie aussi", m.fusionner_doublon(d, "c") is not None
         and m.lire_journal(d)[0]["camera"] == "Mangeoire + Abri + Bassin" and m.lire_journal(d)[0]["duree_s"] == "425")
m.ajouter_ligne(d, visite("e", "10:20:00", 60, "t1", "Abri"))             # bien plus tard : autre visite
m.ajouter_ligne(d, visite("f", "10:20:10", 60, "t2", "Mangeoire"))        # autre tortue
m.ajouter_ligne(d, visite("g", "10:20:20", 60, "", "Mangeoire"))          # inconnue : jamais réunie
m.ajouter_ligne(d, visite("h", "10:20:30", 60, "t1", "Abri"))             # même caméra que « e » : deux passages
verifier("rien d'autre n'est réuni", [m.fusionner_doublon(d, i) for i in "efgh"] == [None] * 4 and len(m.lire_journal(d)) == 5)

# ancien journal sans les colonnes météo : mis à jour sans perte
d2 = Path(tempfile.mkdtemp(prefix="broutille_v18b_"))
(d2 / "visites.csv").write_text(";".join(m.COLONNES[:-2]) + "\nv1;2026-11-01;10:00:00;60;Zoé;Tortue radiée;0.9;a.mp4;;image;;t1;;;Mangeoire\n",
                                encoding="utf-8-sig")
m.ajouter_ligne(d2, visite("v2", "11:00:00", 30, "t1", "Abri", temperature="19.0", pluie="1.2"))
l2 = m.lire_journal(d2)
verifier("colonnes météo ajoutées à un ancien journal", [l["temperature"] for l in l2] == ["", "19.0"] and l2[0]["camera"] == "Mangeoire"
         and l2[1]["pluie"] == "1.2")

# ---------------------------------------------------------------- photo jointe aux alertes
recu = []


class FauxNtfy(BaseHTTPRequestHandler):
    def _lire(self):
        corps = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        recu.append((self.command, self.path, dict(self.headers), corps))
        refus = self.command == "PUT" and self.path.endswith("/refuse-les-photos")
        self.send_response(413 if refus else 200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_PUT = _lire

    def log_message(self, *_):
        pass


faux = ThreadingHTTPServer(("127.0.0.1", 0), FauxNtfy)
threading.Thread(target=faux.serve_forever, daemon=True).start()
serveur = f"http://127.0.0.1:{faux.server_address[1]}"
image = alertes.reduire(np.full((1500, 3000, 3), (40, 120, 60), np.uint8))
from PIL import Image
import io
verifier("photo réduite à 1280 px", image[:2] == b"\xff\xd8" and Image.open(io.BytesIO(image)).size == (1280, 640) and len(image) < 300000)
alertes.envoyer(serveur, "sujet-test", "Zoé ne vient plus manger", "Pas vue depuis 4 jours.", 4, ("turtle", "warning"), image=image)
methode, chemin, entetes, corps = recu[-1]
titre = "".join(p.decode(c or "ascii") if isinstance(p, bytes) else p for p, c in decode_header(entetes["Title"]))
verifier("alerte avec photo : PUT, image en corps, titre accentué lisible", methode == "PUT" and chemin == "/sujet-test"
         and corps == image and titre == "Zoé ne vient plus manger" and entetes["Priority"] == "4"
         and entetes["Filename"] == "broutille.jpg", (methode, chemin, titre))
da = Path(tempfile.mkdtemp(prefix="broutille_v18c_"))
appels = []
a = alertes.Alertes(da, serveur, "refuse-les-photos")
verifier("photo refusée par le serveur : l'alerte part en texte", a.signaler("figee:c1:1", "Image figée", "…", image=lambda: image)
         and [r[0] for r in recu[-2:]] == ["PUT", "POST"] and json.loads(recu[-1][3])["title"] == "Image figée")
b = alertes.Alertes(da, serveur, "sujet-test")
n = len(recu)
verifier("photo introuvable : l'alerte part quand même", b.signaler("absence:t1:x", "Zoé", "…", image=lambda: 1 / 0)
         and recu[-1][0] == "POST" and len(recu) == n + 1)
b.signaler("absence:t1:x", "Zoé", "…", image=lambda: appels.append(1))
verifier("épisode déjà signalé : la photo n'est même pas préparée", not appels and len(recu) == n + 1)
verifier("illisible : pas de photo", alertes.reduire(da / "absente.jpg") is None)

# ---------------------------------------------------------------- météo


class FauxCapteur(BaseHTTPRequestHandler):
    def do_GET(self):
        corps = {"/sonde": b'{"temperature": 21.4, "humidite": 70}', "/pluie": b'{"mm_1h": 2.5, "vent_kmh": 12}',
                 "/liste": b"[1, 2]", "/fou": b'{"temperature": 9999}'}.get(self.path, b"pas du json")
        self.send_response(200)
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)

    def log_message(self, *_):
        pass


capteur = ThreadingHTTPServer(("127.0.0.1", 0), FauxCapteur)
threading.Thread(target=capteur.serve_forever, daemon=True).start()
base = f"127.0.0.1:{capteur.server_address[1]}"
lu = meteo.lire({"meteo_capteurs": f"{base}/sonde, {base}/pluie ; {base}/liste, {base}/fou, {base}/rien"})
verifier("capteurs du réseau : sonde et pluviomètre réunis, réponses bizarres ignorées", lu == {"temp": 21.4, "humidite": 70.0, "pluie": 2.5}, lu)
verifier("adresse qui n'est pas du web refusée", meteo.lire_capteur("file:///C:/Windows/win.ini") == {})
verifier("texte lisible", meteo.texte(lu) == "21,4 °C  ·  70 % d'humidité  ·  pluie 2,5 mm" and meteo.texte({}) == "", meteo.texte(lu))

dm = Path(tempfile.mkdtemp(prefix="broutille_v18d_"))
from datetime import datetime
for jour, temp in (("2026-11-28", 16.0), ("2026-11-29", 17.0), ("2026-11-30", 27.0), ("2026-12-01", 28.0)):
    for heure in (9, 12, 15, 22):
        meteo.noter(dm, {"temp": temp if heure < 20 else 5.0, "humidite": 60, "pluie": 0}, datetime.fromisoformat(f"{jour}T{heure:02d}:00"))
with open(dm / meteo.FICHIER, "a", encoding="utf-8") as f:
    f.write("abîmée;;x\n")
releves = meteo.lire_releves(dm)
journal = [{"date": "2026-11-28", "duree_s": "600"}, {"date": "2026-11-29", "duree_s": "600"},
           {"date": "2026-11-30", "duree_s": "1800"}, {"date": "2026-11-30", "duree_s": "600"}, {"date": "2026-12-01", "duree_s": "2400"},
           {"date": "2026-10-01", "duree_s": "9999"}]                     # jour sans relevé : pas compté
tranches = meteo.repas_selon_temperature(journal, releves)
verifier("relevés relus, ligne abîmée ignorée", len(releves) == 16)
verifier("repas par tranche de température (la nuit ne compte pas)", [(n, round(mn), v) for _l, n, mn, v in tranches] == [(2, 10, 1.0), (2, 40, 1.5)], tranches)
verifier("conclusion : moins de repas par temps frais", "75 %" in meteo.resume_tranches(tranches) and "4 jours" in meteo.resume_tranches(tranches),
         meteo.resume_tranches(tranches))
verifier("une seule tranche : pas de conclusion", meteo.resume_tranches(tranches[:1]) == "")
print(f"\n{ok} vérifications réussies")

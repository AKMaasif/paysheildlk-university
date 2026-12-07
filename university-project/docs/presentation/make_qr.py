"""Makes a QR code picture for the 'Scan and feel how PayShield.lk works' slide.

    python make_qr.py https://your-live-link.example/c  qr.png

Then in PowerPoint: right-click the QR code on the slide, choose Change Picture, and pick qr.png.
Needs:  pip install qrcode[pil]
"""
import sys

import qrcode

url = sys.argv[1] if len(sys.argv) > 1 else "https://github.com/AKMaasif/paysheildlk-university"
out = sys.argv[2] if len(sys.argv) > 2 else "qr.png"
code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=24, border=2)
code.add_data(url)
code.make(fit=True)
code.make_image(fill_color="#0a3d46", back_color="white").convert("RGB").save(out)
print("saved", out, "for", url)

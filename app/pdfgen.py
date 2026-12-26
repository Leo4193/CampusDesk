"""极简 PDF 生成：每页一张 JPEG（DCTDecode），A5 横开。

不依赖任何第三方库，输出最小合法 PDF。
"""

from __future__ import annotations

from io import BytesIO

from PIL import Image

PT_PER_MM = 72 / 25.4


class PdfBuilder:
    def __init__(self, width_mm: float = 210.0, height_mm: float = 148.0):
        self.width = width_mm * PT_PER_MM
        self.height = height_mm * PT_PER_MM
        self.pages: list[bytes] = []          # jpeg bytes
        self.sizes: list[tuple[int, int]] = []

    def add_image(self, img: Image.Image, quality: int = 92) -> None:
        buf = BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=quality, dpi=(300, 300))
        self.pages.append(buf.getvalue())
        self.sizes.append(img.size)

    def build(self) -> bytes:
        if not self.pages:
            raise ValueError("no pages")

        objects: list[bytes] = []

        def add(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        # 占位，稍后回填
        catalog_id = add(b"")
        pages_id = add(b"")

        page_ids = []
        for jpeg, (w, h) in zip(self.pages, self.sizes):
            content = (
                f"q {self.width:.2f} 0 0 {self.height:.2f} 0 0 cm /Im0 Do Q".encode()
            )
            content_id = add(
                b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
            )
            image_id = add(
                b"<< /Type /XObject /Subtype /Image /Width %d /Height %d "
                b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
                b"/Length %d >>\nstream\n" % (w, h, len(jpeg)) + jpeg + b"\nendstream"
            )
            page_id = add(
                (
                    f"<< /Type /Page /Parent {pages_id} 0 R "
                    f"/MediaBox [0 0 {self.width:.2f} {self.height:.2f}] "
                    f"/Resources << /XObject << /Im0 {image_id} 0 R >> >> "
                    f"/Contents {content_id} 0 R >>"
                ).encode()
            )
            page_ids.append(page_id)

        objects[pages_id - 1] = (
            f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}] "
            f"/Count {len(page_ids)} >>"
        ).encode()
        objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode()

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for i, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"

        xref_at = len(out)
        n = len(objects) + 1
        out += f"xref\n0 {n}\n".encode()
        out += b"0000000000 65535 f \n"
        for off in offsets[1:]:
            out += f"{off:010d} 00000 n \n".encode()
        out += (
            f"trailer\n<< /Size {n} /Root {catalog_id} 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
        ).encode()
        return bytes(out)

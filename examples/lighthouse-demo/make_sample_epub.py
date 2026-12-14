"""Build examples/lighthouse-demo/the-lighthouse-keeper.epub (an original two-chapter story, CC0)."""
import zipfile, sys
from pathlib import Path

CH = [
 ("Chapter 1: The Last Boat", [
  "The last boat left the harbour at dusk, and Anna stood on the pier until its lantern was a speck on the water.",
  "“You could have gone with them,” said Marcus.",
  "“Someone has to tell the lamp it is not alone,” Anna whispered.",
  "Marcus laughed, and the sound rolled up the stone stairs ahead of them."]),
 ("Chapter 2: The Lamp", [
  "At the top of the tower the great lamp was cold. Marcus wiped the glass with his sleeve while the wind pushed at the shutters.",
  "“Do you think it still works?” asked Anna.",
  "“Light it and find out,” Marcus replied.",
  "Anna struck a match. Far below, the sea turned gold."]),
]
def build(dest: Path) -> None:
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        items = "".join(f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>' for i in range(len(CH)))
        refs = "".join(f'<itemref idref="c{i}"/>' for i in range(len(CH)))
        z.writestr("OEBPS/content.opf", f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>The Lighthouse Keeper</dc:title><dc:creator>Demo Author</dc:creator></metadata><manifest>{items}</manifest><spine>{refs}</spine></package>')
        for i, (title, paras) in enumerate(CH):
            body = "".join(f"<p>{p}</p>" for p in paras)
            z.writestr(f"OEBPS/c{i}.xhtml", f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>{title}</title></head><body><h1>{title}</h1>{body}</body></html>')
if __name__ == "__main__":
    build(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name("the-lighthouse-keeper.epub")))

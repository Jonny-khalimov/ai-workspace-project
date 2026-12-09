"""The ONE XML parser configuration our own code uses (lxml).

XXE ("XML External Entity") attack: an XML file declares an entity that points at a local file
or URL, e.g. <!ENTITY x SYSTEM "file:///etc/passwd">, and uses &x; in the text. A careless
parser replaces &x; with the file's content, which would then end up in our chunks and answers.
A "billion laughs" file nests entities so one entity expands to gigabytes.

This parser:
  resolve_entities=False  entities are never replaced (neither external nor internal)
  load_dtd=False          the DTD is not loaded (no external DTD fetch)
  no_network=True         lxml never opens a URL
  huge_tree=False         lxml's own limits on depth and text size stay on

Library parsers we rely on are checked by tests (tests/ingestion/test_file_safety.py):
python-docx uses its own lxml parser with resolve_entities=False, and openpyxl uses the
standard library's ElementTree (expat), which does not fetch external entities and has
billion-laughs protection.
"""

from lxml import etree

SAFE_XML_PARSER = etree.XMLParser(
    resolve_entities=False,
    load_dtd=False,
    dtd_validation=False,
    no_network=True,
    huge_tree=False,
    remove_comments=True,
)

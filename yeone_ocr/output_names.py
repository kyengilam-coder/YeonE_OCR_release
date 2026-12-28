"""Dated document names; same-day saves keep earlier versions."""
from datetime import datetime, timedelta
from pathlib import Path
import hashlib
import os
import re


ROOM = 78          # what a save adds to the name of the document: its temporary folder, the date, "_normalization.json", the temporary name
INSIDE = 112       # the longest name of a working file in the folder of a book, while it is written
FULL_PATH = 250    # Windows opens no longer path (260) unless a setting of the system is changed
NAME_BYTES = 170   # Linux and macOS count the bytes of one name (255)


def _mark(name):
    return "~" + hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:4]


def names_pattern(name):
    """A regular expression for the whole name and for what it was cut to in any folder."""
    return rf"(?:{re.escape(name)}|[^/\\\\]{{1,120}}{_mark(name)})"


def short_name(name, room, *, least=24):
    """``name``, or its beginning and a mark made from the whole of it when it does not fit in ``room`` characters."""
    room = max(least, min(room, 120))
    most = 4 * room if _limited() else NAME_BYTES             # Windows counts characters
    if len(name.encode("utf-16-le", "surrogatepass")) // 2 <= room and len(name.encode("utf-8", "surrogatepass")) <= most:
        return name
    mark = _mark(name)
    kept = name[:room]
    while len(kept.encode("utf-16-le", "surrogatepass")) // 2 + len(mark) > room or len(kept.encode("utf-8", "surrogatepass")) + len(mark) > most:
        kept = kept[:-1]
    return kept.rstrip(" .") + mark


def _limited():
    return os.name == "nt"


def book_stem(directory, pdf):
    """The book's name in the names of its documents, cut where the whole path would become too long to save."""
    return short_name(Path(pdf).stem, FULL_PATH - ROOM - 1 - len(str(Path(directory).absolute())) if _limited() else 120)


def result_folder(path, ending="_YeonE_OCR", *, name=None):
    """The folder of a book beside its PDF: <name>_YeonE_OCR, with a cut name where the files in it would get too long a path.
    A folder that is there under the whole name stays in use."""
    path = Path(path)
    name = name or path.stem
    whole = path.with_name(name + ending)
    room = 120
    if _limited():
        left = FULL_PATH - len(str(path.absolute().parent))
        room = min(left - INSIDE, (left - ROOM - 5) // 2)     # as much for the folder as for the documents in it
    short = short_name(name, room - len(ending))
    try:
        if whole.is_dir():
            return whole
        if len(name) > 20:                              # cut in another place, and moved here with its book
            tail = _mark(name) + ending
            for folder in path.parent.iterdir():
                if folder.name.endswith(tail) and name.startswith(folder.name[:-len(tail)]) and folder.is_dir():
                    return folder
    except OSError:                                          # a name the system does not even look up
        pass
    return whole if short == name else path.with_name(short + ending)


def next_document_path(directory, pdf, suffix, *, now=None):
    directory = Path(directory)
    stem = book_stem(directory, pdf)
    moment = now or datetime.now().astimezone()
    extensions = {'.hwpx', '.pdf', '.docx', suffix.lower()}
    output_names = re.compile(rf"({re.escape(stem)} - \d{{6}}_\d{{6}})(?:_\d{{2,}})?", re.I)
    occupied = set()
    if directory.is_dir():
        for path in directory.iterdir():
            match = output_names.fullmatch(path.stem)
            if match and path.suffix.lower() in extensions:
                occupied.add(match[1].casefold())
    # A second-resolution name must still preserve a file saved in the same
    # second. A numbered part also occupies the timestamp of its volume.
    while True:
        name = f'{stem} - {moment:%y%m%d_%H%M%S}'
        if name.casefold() not in occupied:
            return directory / (name + suffix)
        moment += timedelta(seconds=1)


def latest_document_path(directory, pdf, suffix):
    directory=Path(directory);stem=book_stem(directory,pdf)
    pattern=re.compile(names_pattern(Path(pdf).stem)+r' - (?:\d{6}(?:_\d{6})?|\d{8}(?:_\d{2})?)(?: - v[1-9]\d*)?(?:_\d{2})?'+re.escape(suffix)+r'$',re.I)
    files=[p for p in directory.iterdir() if p.is_file() and pattern.fullmatch(p.name)] if directory.is_dir() else []
    if files:return max(files,key=lambda p:(p.stat().st_mtime_ns,p.name))
    legacy=directory/(stem+'_글자층.pdf') if suffix.lower()=='.pdf' else directory/(stem+suffix)
    return legacy if legacy.is_file() else next_document_path(directory,pdf,suffix)

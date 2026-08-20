from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

try:
    from docx import Document
except ImportError:
    Document = None

try:
    from send2trash import send2trash
except ImportError:
    send2trash = None


@dataclass
class WorkResult:
    ok: bool
    message: str
    data: dict | None = None


class FileWorkTool:
    """Controlled file/document automation for FRIDAY.

    The tool is deliberately limited to the current Windows user's normal
    folders. It does not execute arbitrary shell commands and destructive file
    deletion goes through the Recycle Bin when send2trash is available.
    """

    IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
    DOC_EXTS = {".doc", ".docx", ".pdf", ".txt", ".rtf", ".odt"}
    VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"}
    AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg"}
    ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tar", ".gz"}

    def __init__(self):
        self.home = Path.home()
        self.allowed_roots = self._build_allowed_roots()

    def _build_allowed_roots(self) -> dict[str, Path]:
        roots = {
            "home": self.home,
            "desktop": self.home / "Desktop",
            "documents": self.home / "Documents",
            "downloads": self.home / "Downloads",
            "pictures": self.home / "Pictures",
            "music": self.home / "Music",
            "videos": self.home / "Videos",
        }
        # OneDrive often redirects Windows known folders.
        onedrive = Path(os.environ.get("OneDrive", "")) if os.environ.get("OneDrive") else None
        if onedrive and onedrive.exists():
            for name in ("Desktop", "Documents", "Pictures"):
                candidate = onedrive / name
                if candidate.exists():
                    roots[name.lower()] = candidate
        return roots

    @staticmethod
    def _norm_name(value: str) -> str:
        return re.sub(r"\s+", " ", value.strip().strip('"').strip("'"))

    def resolve_folder(self, name: str | None, default: str = "documents") -> Path:
        key = self._norm_name(name or default).lower()
        key = re.sub(r"\s+folder$", "", key)
        aliases = {
            "download": "downloads",
            "my downloads": "downloads",
            "document": "documents",
            "my documents": "documents",
            "picture": "pictures",
            "my pictures": "pictures",
            "desktop folder": "desktop",
            "user": "home",
            "user folder": "home",
        }
        key = aliases.get(key, key)
        path = self.allowed_roots.get(key)
        if path is None:
            raise ValueError(f"I only work inside your Desktop, Documents, Downloads, Pictures, Music, Videos, or user folder.")
        path.mkdir(parents=True, exist_ok=True)
        return path.resolve()

    def _is_allowed(self, path: Path) -> bool:
        try:
            resolved = path.resolve()
        except Exception:
            return False
        for root in set(self.allowed_roots.values()):
            try:
                resolved.relative_to(root.resolve())
                return True
            except ValueError:
                continue
        return False

    @staticmethod
    def _safe_filename(name: str, extension: str | None = None) -> str:
        name = re.sub(r'[<>:"/\\|?*]+', "_", name).strip(" .")
        if not name:
            name = "Friday Document"
        if extension and not name.lower().endswith(extension.lower()):
            name += extension
        return name

    def create_word_document(
        self,
        title: str,
        content: str = "",
        folder: str = "documents",
        open_after: bool = True,
    ) -> WorkResult:
        if Document is None:
            return WorkResult(False, "Word document support isn't installed. Run python -m pip install python-docx.")
        try:
            target_dir = self.resolve_folder(folder)
            filename = self._safe_filename(title, ".docx")
            path = target_dir / filename
            doc = Document()
            if content.strip():
                for block in re.split(r"\n\s*\n", content.strip()):
                    doc.add_paragraph(block.strip())
            doc.save(path)
            if open_after:
                try:
                    os.startfile(str(path))
                except Exception:
                    pass
            return WorkResult(True, f"I created {path.name} in {target_dir.name} and opened it.", {"path": str(path)})
        except Exception as exc:
            return WorkResult(False, f"I couldn't create the Word document: {exc}")

    def append_to_word_document(self, query: str, text: str) -> WorkResult:
        if Document is None:
            return WorkResult(False, "Word document support isn't installed. Run python -m pip install python-docx.")
        match = self.find_best(query, extensions={".docx"})
        if not match:
            return WorkResult(False, f"I couldn't find a Word document matching {query}.")
        try:
            doc = Document(str(match))
            doc.add_paragraph(text)
            doc.save(str(match))
            return WorkResult(True, f"I added the text to {match.name}.", {"path": str(match)})
        except Exception as exc:
            return WorkResult(False, f"I couldn't edit {match.name}: {exc}")

    def create_folder(self, name: str, location: str = "documents") -> WorkResult:
        try:
            parent = self.resolve_folder(location)
            safe = self._safe_filename(name)
            path = parent / safe
            path.mkdir(parents=True, exist_ok=True)
            return WorkResult(True, f"Folder {path.name} is ready in {parent.name}.", {"path": str(path)})
        except Exception as exc:
            return WorkResult(False, f"I couldn't create that folder: {exc}")

    def _iter_files(self, folder: str | None = None) -> Iterable[Path]:
        roots = [self.resolve_folder(folder)] if folder else list(dict.fromkeys(self.allowed_roots.values()))
        seen: set[str] = set()
        for root in roots:
            if not root.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                # Avoid crawling hidden/system-ish application folders inside the user profile.
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in {"AppData", "node_modules", ".venv"}]
                for fn in filenames:
                    p = Path(dirpath) / fn
                    key = str(p).lower()
                    if key not in seen:
                        seen.add(key)
                        yield p

    def find_best(
        self,
        query: str,
        folder: str | None = None,
        extensions: set[str] | None = None,
    ) -> Path | None:
        q = self._norm_name(query).lower()
        q_tokens = [x for x in re.split(r"\W+", q) if x]
        candidates: list[tuple[int, float, Path]] = []
        for p in self._iter_files(folder):
            if extensions and p.suffix.lower() not in extensions:
                continue
            name = p.name.lower()
            stem = p.stem.lower()
            score = 0
            if q == name or q == stem:
                score += 100
            if q and q in name:
                score += 50
            score += sum(8 for tok in q_tokens if tok in name)
            if score:
                try:
                    mt = p.stat().st_mtime
                except OSError:
                    mt = 0
                candidates.append((score, mt, p))
        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return candidates[0][2]

    def latest_file(self, folder: str = "downloads", kind: str | None = None) -> WorkResult:
        ext_map = {
            "image": self.IMAGE_EXTS,
            "picture": self.IMAGE_EXTS,
            "photo": self.IMAGE_EXTS,
            "document": self.DOC_EXTS,
            "pdf": {".pdf"},
            "video": self.VIDEO_EXTS,
            "music": self.AUDIO_EXTS,
            "audio": self.AUDIO_EXTS,
            "file": None,
        }
        extensions = ext_map.get((kind or "file").lower())
        try:
            files = []
            for p in self._iter_files(folder):
                if extensions and p.suffix.lower() not in extensions:
                    continue
                try:
                    files.append((p.stat().st_mtime, p))
                except OSError:
                    pass
            if not files:
                return WorkResult(False, f"I couldn't find a {kind or 'file'} in {folder}.")
            _, p = max(files, key=lambda x: x[0])
            try:
                os.startfile(str(p.parent))
            except Exception:
                pass
            return WorkResult(True, f"The latest {kind or 'file'} is {p.name}. I opened its folder.", {"path": str(p)})
        except Exception as exc:
            return WorkResult(False, f"I couldn't check the latest file: {exc}")

    def open_file(self, query: str, folder: str | None = None) -> WorkResult:
        p = self.find_best(query, folder=folder)
        if not p:
            return WorkResult(False, f"I couldn't find a file matching {query}.")
        try:
            os.startfile(str(p))
            return WorkResult(True, f"Opening {p.name}.", {"path": str(p)})
        except Exception as exc:
            return WorkResult(False, f"I found {p.name}, but couldn't open it: {exc}")

    def move_file(self, query: str, destination: str, source_folder: str | None = None) -> WorkResult:
        p = self.find_best(query, folder=source_folder)
        if not p:
            return WorkResult(False, f"I couldn't find a file matching {query}.")
        try:
            dest_dir = self.resolve_folder(destination)
            dest = dest_dir / p.name
            if dest.exists():
                dest = dest_dir / f"{p.stem}_{int(time.time())}{p.suffix}"
            shutil.move(str(p), str(dest))
            return WorkResult(True, f"I moved {p.name} to {dest_dir.name}.", {"path": str(dest)})
        except Exception as exc:
            return WorkResult(False, f"I couldn't move the file: {exc}")

    def copy_file(self, query: str, destination: str, source_folder: str | None = None) -> WorkResult:
        p = self.find_best(query, folder=source_folder)
        if not p:
            return WorkResult(False, f"I couldn't find a file matching {query}.")
        try:
            dest_dir = self.resolve_folder(destination)
            dest = dest_dir / p.name
            if dest.exists():
                dest = dest_dir / f"{p.stem}_copy_{int(time.time())}{p.suffix}"
            shutil.copy2(str(p), str(dest))
            return WorkResult(True, f"I copied {p.name} to {dest_dir.name}.", {"path": str(dest)})
        except Exception as exc:
            return WorkResult(False, f"I couldn't copy the file: {exc}")

    def rename_file(self, query: str, new_name: str, folder: str | None = None) -> WorkResult:
        p = self.find_best(query, folder=folder)
        if not p:
            return WorkResult(False, f"I couldn't find a file matching {query}.")
        try:
            safe = self._safe_filename(new_name)
            if not Path(safe).suffix:
                safe += p.suffix
            dest = p.with_name(safe)
            if dest.exists():
                return WorkResult(False, f"A file named {dest.name} already exists.")
            p.rename(dest)
            return WorkResult(True, f"I renamed {p.name} to {dest.name}.", {"path": str(dest)})
        except Exception as exc:
            return WorkResult(False, f"I couldn't rename the file: {exc}")

    def deletion_preview(self, query: str, folder: str | None = None) -> WorkResult:
        p = self.find_best(query, folder=folder)
        if not p:
            return WorkResult(False, f"I couldn't find a file matching {query}.")
        if not self._is_allowed(p):
            return WorkResult(False, "That file is outside FRIDAY's allowed folders.")
        try:
            size_mb = p.stat().st_size / (1024 ** 2)
        except OSError:
            size_mb = 0
        return WorkResult(
            True,
            f"I found {p.name}, {size_mb:.1f} megabytes. Say yes to move it to the Recycle Bin, or cancel.",
            {"path": str(p)},
        )

    def delete_to_recycle_bin(self, path: str) -> WorkResult:
        p = Path(path)
        if not p.exists():
            return WorkResult(False, "That file no longer exists.")
        if not self._is_allowed(p):
            return WorkResult(False, "I won't delete files outside your normal user folders.")
        if send2trash is None:
            return WorkResult(False, "Safe deletion isn't installed. Run python -m pip install Send2Trash.")
        try:
            send2trash(str(p))
            return WorkResult(True, f"I moved {p.name} to the Recycle Bin.")
        except Exception as exc:
            return WorkResult(False, f"I couldn't move that file to the Recycle Bin: {exc}")

    def largest_files(self, folder: str = "downloads", limit: int = 5) -> WorkResult:
        try:
            rows = []
            for p in self._iter_files(folder):
                try:
                    rows.append((p.stat().st_size, p))
                except OSError:
                    pass
            rows.sort(reverse=True, key=lambda x: x[0])
            rows = rows[: max(1, min(limit, 10))]
            if not rows:
                return WorkResult(False, f"I couldn't find files in {folder}.")
            summary = "; ".join(f"{p.name}, {size/(1024**2):.0f} MB" for size, p in rows)
            return WorkResult(True, f"The largest files in {folder} are: {summary}.")
        except Exception as exc:
            return WorkResult(False, f"I couldn't analyze file sizes: {exc}")

    def temp_cleanup_preview(self) -> WorkResult:
        temp = Path(tempfile.gettempdir())
        total = 0
        count = 0
        cutoff = time.time() - 24 * 3600  # don't touch files modified in the last 24h
        try:
            for p in temp.iterdir():
                try:
                    if p.stat().st_mtime >= cutoff:
                        continue
                    if p.is_file():
                        total += p.stat().st_size
                        count += 1
                    elif p.is_dir():
                        # Estimate only; permission errors are ignored.
                        for f in p.rglob("*"):
                            try:
                                if f.is_file():
                                    total += f.stat().st_size
                            except OSError:
                                pass
                        count += 1
                except OSError:
                    pass
            return WorkResult(
                True,
                f"I found about {total/(1024**2):.0f} megabytes of temporary items older than one day. "
                f"Say yes to clean what Windows allows, or cancel.",
                {"temp_dir": str(temp), "cutoff": cutoff, "approx_bytes": total, "items": count},
            )
        except Exception as exc:
            return WorkResult(False, f"I couldn't inspect temporary files: {exc}")

    def clean_temp(self, cutoff: float | None = None) -> WorkResult:
        temp = Path(tempfile.gettempdir())
        cutoff = cutoff or (time.time() - 24 * 3600)
        freed = 0
        removed = 0
        for p in list(temp.iterdir()):
            try:
                if p.stat().st_mtime >= cutoff:
                    continue
                size = 0
                if p.is_file():
                    size = p.stat().st_size
                    p.unlink()
                elif p.is_dir():
                    for f in p.rglob("*"):
                        try:
                            if f.is_file():
                                size += f.stat().st_size
                        except OSError:
                            pass
                    shutil.rmtree(p)
                freed += size
                removed += 1
            except (OSError, PermissionError):
                # Files currently used by Windows/apps are intentionally skipped.
                continue
        return WorkResult(True, f"Cleanup finished. I removed {removed} temporary items and freed about {freed/(1024**2):.0f} megabytes.")

    def organize_downloads_preview(self) -> WorkResult:
        folder = self.resolve_folder("downloads")
        movable = [p for p in folder.iterdir() if p.is_file()]
        return WorkResult(
            True,
            f"I found {len(movable)} files directly in Downloads. Say yes to organize them into Documents, Images, Videos, Audio, Archives, and Other folders, or cancel.",
            {"folder": str(folder)},
        )

    def organize_downloads(self) -> WorkResult:
        folder = self.resolve_folder("downloads")
        groups = {
            "Documents": self.DOC_EXTS,
            "Images": self.IMAGE_EXTS,
            "Videos": self.VIDEO_EXTS,
            "Audio": self.AUDIO_EXTS,
            "Archives": self.ARCHIVE_EXTS,
        }
        moved = 0
        for p in list(folder.iterdir()):
            if not p.is_file():
                continue
            category = "Other"
            for name, exts in groups.items():
                if p.suffix.lower() in exts:
                    category = name
                    break
            dest_dir = folder / category
            dest_dir.mkdir(exist_ok=True)
            dest = dest_dir / p.name
            if dest.exists():
                dest = dest_dir / f"{p.stem}_{int(time.time())}{p.suffix}"
            try:
                shutil.move(str(p), str(dest))
                moved += 1
            except OSError:
                pass
        return WorkResult(True, f"I organized {moved} files in Downloads.")

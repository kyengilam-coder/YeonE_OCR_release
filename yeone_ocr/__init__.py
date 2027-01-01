"""YeonE_OCR · 연어OCR — 세로쓰기 한자·한글 혼용 문헌 OCR·교정 처리기.

원본 이미지를 최종 증거로 삼아 로컬 OCR → 어려운 구간의 선택적 AI 검증 →
사람의 제안 채택·교정 → HWPX/DOCX·검색 PDF와 검수 보고를 연결한다.
기존 전체 쪽 AI 판독은 명시적으로 선택할 수 있으며 원시 판독·AI 제안·사람 교정을 구분한다.
"""
__version__ = "1.2.108"

import os as _os

if _os.name == "nt":
    # Windows looks for a bare program name (and shutil.which for a CLI) in the current folder
    # too. The portable exe is often run from Downloads, where a planted claude.exe or npm.cmd
    # would otherwise be found before the real one. Child processes inherit the setting.
    _os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")

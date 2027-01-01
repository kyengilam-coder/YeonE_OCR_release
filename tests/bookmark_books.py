"""Invented books, each with what once went wrong with its bookmarks (test_bookmark_cases).

A new fault of a real book goes in here first, its shape only: no line, name or picture of the real one. ``wrong`` says what
was seen; the rest says what the book has, so that every way of making the bookmarks can be held against it."""
from dataclasses import dataclass, field

from test_outline_fill import entries as herb_page
from test_pdf_outline import BODY, numbered_book, reading

PLAIN, BOLD, BLUE = {"kind": 1}, {"kind": 1, "bold": True}, {"kind": 1, "color": (0, 0, 1), "bold": True}


@dataclass
class Book:
    name: str
    wrong: str
    pages: list
    heads: dict = field(default_factory=dict)                # as the pages set them: {page: [[level, title]]}
    own: list = field(default_factory=list)                  # the original's bookmarks
    volumes: dict = field(default_factory=dict)              # {number: page}
    chapters: dict = field(default_factory=dict)             # {title: page}
    entries: dict = field(default_factory=dict)              # {title: (page, number of its volume)}
    contents: int = 0                                        # its first page
    listed: tuple = ()                                       # every page of the contents
    index: int = 0
    strokes: tuple = ()                                      # parts of the index
    never: tuple = ()                                        # in no title

    @property
    def total(self):
        return max(p["pdf_page"] for p in self.pages)


def _two_columns(name, wrong, own=()):
    pages, heads, herbs = numbered_book()
    return Book(name, wrong, pages, heads, list(own), {k + 1: 5 + k * 4 for k in range(5)}, {},
                {f"{n}. {t}": (6 + (n - 1) // 8 * 4 + (n - 1) % 8 // 3, (n - 1) // 8 + 1) for n, t in enumerate(herbs, 1)},
                2, (2, 3, 4), 25, () if own else (2, 3, 12, 14), ("8 1", "8112", "新补", "新補", "……"))


def _stub(*more):
    rows = [[1, "표지", 1, BOLD], *more, [1, "목록", 2, BOLD], [1, "권제1", 5, BOLD], [1, "약명색인", 25, BOLD], [2, "2-3획", 25, BOLD], [2, "12획", 26, BOLD]]
    return rows


def _herbal():
    """Volumes the original names, the herbs by hand below one of them only."""
    names = [("甘草", "人參"), ("白朮", "黃耆"), ("當歸", "川芎"), ("桂枝", "麻黃")]
    pages = [reading(1, "표지")]
    for k, pair in enumerate(names):
        pages.append(herb_page(2 + k * 2, pair[:1]))
        pages.append(herb_page(3 + k * 2, pair[1:] + (("防風", "細辛")[k % 2],)))
        pages[-2]["merged"]["regions"].insert(0, {**pages[-2]["merged"]["regions"][0], "bbox": [10, 100, 50, 900],
                                                  "paragraphs": [dict(columns=[dict(col_from_right=1, text=f"卷第{'一二三四'[k]}")], continues_from_previous=False)]})
    own = [[1, "표지", 1, BLUE], *([1, f"권제{k + 1}", 2 + k * 2, BLUE] for k in range(3)), [1, "권제4", 8, BLUE], [2, "계지", 8, PLAIN], [2, "마황", 9, PLAIN], [2, "세신", 9, PLAIN]]
    sound = {"甘草": "감초", "人參": "인삼", "白朮": "백출", "黃耆": "황기", "當歸": "당귀", "川芎": "천궁", "桂枝": "계지", "麻黃": "마황"}
    return Book("빈권", "권 아래의 약재가 한 권에만 있고 나머지 권은 비어 있었다", pages, {2 + k * 2: [[2, f"卷第{'一二三四'[k]}"]] for k in range(4)}, own,
                {k + 1: 2 + k * 2 for k in range(4)}, {}, {sound[t]: (2 + k * 2 + i, k + 1) for k, pair in enumerate(names) for i, t in enumerate(pair)}, never=("무독", "생산곡"))


def _brackets():
    parts, herbs = ["玉部", "穀部", "木部", "果部", "菜部"], [a + b for a in "甲乙丙丁戊" for b in "草木花石"]
    title = lambda k: f"『靑山本草』{parts[k]}卷第{'一二三四五'[k]}"
    at = lambda k: 4 + k * 3
    pages = [reading(1, "靑山本草", BODY),
             reading(2, "目錄", *sum(([title(k), *(f"{t} ………({at(k)})" for t in herbs[k * 4:k * 4 + 4])] for k in range(3)), [])),
             reading(3, *sum(([title(k), *(f"{t} ………({at(k)})" for t in herbs[k * 4:k * 4 + 4])] for k in range(3, 5)), []))]
    cut = {1: "『靑山本草』部卷第二", 3: "『靑山本草』果部卷第"}
    for k in range(5):
        pages += [reading(at(k), cut.get(k, title(k)), BODY), reading(at(k) + 1, BODY), reading(at(k) + 2, BODY)]
    pages += [reading(19, "藥名索引", "二畫", "丁草 …… 3", "三畫", "己花 …… 5"), reading(20, "四畫", "戊石 …… 9")]
    heads = {3: [[2, title(3)]], **{at(k): [[2, cut.get(k, title(k))]] for k in range(5)}, 19: [[3, "藥名索引"], [4, "二畫"], [4, "三畫"]], 20: [[4, "四畫"]]}
    return Book("괄호쪽수", "쪽수를 괄호에 적은 목차의 둘째 쪽부터 권으로 들어가고, 글자가 빠진 권 이름이 그대로 나왔다", pages, heads, [], {k + 1: at(k) for k in range(5)},
                contents=2, listed=(2, 3), index=19, strokes=(2, 3, 4), never=("(4", "(7", "……"))


def _ordinary():
    pages = [reading(1, "머리말", BODY), reading(2, "차례", "제1권 산 …… 3", "제1장 봉우리 …… 3", "제2장 골짜기 …… 6", "제2권 물 …… 9", "제1장 샘 …… 9", "제2장 바다 …… 12", "찾아보기 …… 15")]
    heads = {1: [[3, "머리말"]], 2: [[3, "차례"]], 3: [[2, "제1권 산"], [3, "제1장 봉우리"]], 4: [[4, "제1절 높은 봉"]], 6: [[3, "제2장 골짜기"]],
             9: [[2, "제2권 물"], [3, "제1장 샘"]], 12: [[3, "제2장 바다"]], 15: [[3, "찾아보기"]]}
    pages += [reading(n, *(t for _l, t in heads.get(n, ())), *(["골짜기 6", "바다 12", "봉우리 3", "샘 9"] if n == 15 else [BODY, BODY])) for n in range(3, 16)]
    return Book("권장절", "목차와 찾아보기가 빠지고, 권·장·절의 색과 단계가 구별되지 않았다", pages, heads, [], {1: 3, 2: 9},
                {"제1장 봉우리": 3, "제2장 골짜기": 6, "제1장 샘": 9, "제2장 바다": 12, "제1절 높은 봉": 4}, contents=2, listed=(2,), index=15)


def _years():
    names = ["제1권 1876-1910", "제2권 1910-1945", "제3권 1945-1960", "제4권 1960-1987"]
    at = {k + 1: 3 + 5 * k for k in range(4)}
    pages = [reading(1, "머리말", BODY), reading(2, "차례", *(f"{t} …… {at[k + 1]}" for k, t in enumerate(names)))]
    pages += [reading(n, *(t for k, t in enumerate(names, 1) if at[k] == n), BODY, BODY) for n in range(3, 25)]
    return Book("연도권", "연도가 든 권 이름을 통계표의 줄로 잘못 보고 지웠다", pages, {at[k]: [[2, t]] for k, t in enumerate(names, 1)},
                [[1, "머리말", 1, BLUE], *([1, t, at[k], BLUE] for k, t in enumerate(names, 1))], at, contents=2, listed=(2,))


def _contents_behind():
    names = ["제1권 봄", "제2권 여름", "제3권 가을", "제4권 겨울"]
    at = {k + 1: 3 + 5 * k for k in range(4)}
    pages = [reading(1, *names), *(reading(n, *(t for k, t in enumerate(names, 1) if at[k] == n), BODY, BODY) for n in range(2, 24)),
             reading(24, "목차", *(f"{t} …… {at[k]}" for k, t in enumerate(names, 1)))]
    return Book("끝목차", "속표지에 권 이름이 모두 적히고 목차가 책 끝에 있으면 권이 사라졌다", pages, {1: [[2, t] for t in names], **{at[k]: [[2, t]] for k, t in enumerate(names, 1)}},
                [], at, contents=24, listed=(24,))


def _asked_again():
    names = [a + b for a in "甲乙丙丁戊己" for b in "草木花石水火"]
    pages = [reading(1, "목차", *(f"{k}. {t} …… {(k - 1) // 6 + 2}" for k, t in enumerate(names, 1)))]
    pages += [reading(p + 2, *(f"{p * 6 + k + 1}. {t} 味甘，平" for k, t in enumerate(names[p * 6:p * 6 + 6]))) for p in range(6)]
    pages.append(reading(8, "복습 문제", *(f"{k}. {t}" for k, t in enumerate(names, 1) if k % 2)))
    return Book("복습문제", "책 끝의 복습 문제에 같은 번호가 다시 나오면 항목이 모두 사라졌다", pages, entries={f"{k}. {t}": ((k - 1) // 6 + 2, 0) for k, t in enumerate(names, 1)},
                contents=1, listed=(1,))


def _problems():
    chapters = {f"제{k + 1}장 {t}의 이해": 1 + k * 5 for k, t in enumerate(("세포", "혈액", "신경"))}
    pages = [reading(n + 1, *([t for t, p in chapters.items() if p == n + 1]), *(f"{n * 4 + k}. {'갑을병정'[k - 1]}{'동서남북중'[n % 5]}의 정의를 쓰시오" for k in range(1, 5)), BODY) for n in range(15)]
    pages += [reading(16, "정답 및 해설", *(f"{k}. 정답 ③" for k in range(1, 61))), reading(17, "참고문헌", *(f"{k}. 김갑동, 『산의 책』, 2001." for k in range(1, 41)))]
    return Book("문제집", "문제 번호, 정답, 참고문헌이 책갈피로 들어갔다", pages, {p: [[2, t]] for t, p in chapters.items()}, chapters=chapters, never=("쓰시오", "정답 ③", "김갑동", "의 정의"))


def _lists_of_volumes():
    """Each volume opens with its title over a list of its herbs, of one page or two, which the AI's edit calls a contents."""
    parts, herbs = ["玉石部上品", "玉石部中品", "草部上品", "草部下品"], [a + b for a in "甲乙丙丁戊己庚辛" for b in "草木花石水火"]
    title = lambda k: f"《靑山本草》 {parts[k]}卷第{'一二三四'[k]}"
    at = lambda k: 3 + k * 6
    of = lambda k: list(enumerate(herbs, 1))[k * 12:k * 12 + 12]
    pages = [reading(1, "靑山本草", BODY), reading(2, "目錄", *(f"{title(k)} …… {at(k)}" for k in range(4)))]
    for k in range(4):
        first = of(k)[:8] if k % 2 else of(k)
        pages.append(reading(at(k), regions=[[title(k), "太常少卿校正醫書官臣某等奉敕修", *(f"{n}. {t}本經" for n, t in first)]]))
        pages.append(reading(at(k) + 1, regions=[[f"{n}. {t}本經" for n, t in of(k)[8:]] + ["右合十二種"]]) if k % 2 else reading(at(k) + 1, BODY))
        pages += [reading(at(k) + 2 + j, *(f"{n}. {t} 味甘，平，無毒。主寒熱，安五臟" for n, t in of(k)[j * 3:j * 3 + 3])) for j in range(4)]
    heads = {2: [[3, "차례"]], **{at(k): [[3, "차례"]] for k in range(4)}, **{at(k) + 1: [[3, "차례"]] for k in (1, 3)}}
    return Book("권머리목록", "권 제목 아래에 약재 목록이 있는 쪽이 모두 목차가 되고 권 이름이 사라졌다", pages, heads, [], {k + 1: at(k) for k in range(4)},
                entries={f"{n}. {t}": (at(k) + 2 + (n - 1) % 12 // 3, k + 1) for k in range(4) for n, t in of(k)}, contents=2, listed=(2,), never=("太常", "右合"))


BOOKS = [
    _two_columns("두단목차", "두 단 목차의 줄과 통계표가 권으로 들어가고, 번호 항목이 빠지고, 획수가 색인과 같은 단계였다"),
    _two_columns("적은원본", "원본에 권제1과 색인만 있으면 권만 채우고 그 아래를 비워 두었다", _stub()),
    _two_columns("표가든원본", "예전 판이 통계표의 줄로 만든 권 책갈피가 원본에 남아 있으면 진짜 권을 막았다",
                 _stub([1, "권제2 조운부8112", 1, BOLD], [1, "권제3 용마부", 1, BOLD], [1, "권제4 초부", 1, BOLD])),
    _herbal(), _brackets(), _ordinary(), _years(), _contents_behind(), _asked_again(), _problems(), _lists_of_volumes()]

"""Тесты детерминированной части (без LLM)."""
import chess
import pytest

from coach import facts as F
from coach import validator
from coach.winpct import cp_to_winpct, grade


def test_see_winning_capture():
    board = chess.Board("4k2r/8/8/8/8/8/8/4K2R w - - 0 1")
    move = chess.Move.from_uci("h1h8")
    assert board.is_capture(move)
    assert F.see(board, move) == 500  # ладья без защиты


def test_see_losing_capture():
    board = chess.Board("8/8/4k3/3p4/8/2N5/8/4K3 w - - 0 1")
    move = chess.Move.from_uci("c3d5")
    assert board.is_capture(move)
    assert F.see(board, move) < 0  # пешку отдаёт король, конь теряется


def test_loose_pieces():
    board = chess.Board("4r3/8/8/8/8/8/4P3/K7 b - - 0 1")
    loose = F.loose_pieces(board, chess.WHITE)
    assert [x["square"] for x in loose] == ["e2"]
    assert loose[0]["defended"] is False


def test_pawn_structure():
    board = chess.Board("4k3/8/8/8/8/8/PP3P1P/4K3 w - - 0 1")
    ps = F.pawn_structure(board, chess.WHITE)
    assert ps["count"] == 4
    assert ps["doubled"] == 0


def test_fork_detection():
    board = chess.Board("r3k3/2N5/8/8/8/8/8/4K3 w - - 0 1")
    targets = F.fork_targets(board, chess.WHITE, chess.C7)
    assert len(targets) >= 2


def test_annotate_pv_marks_capture():
    board = chess.Board("4k3/8/8/8/8/8/4p3/4K3 w - - 0 1")
    # белый король забирает пешку e2
    pv = [chess.Move.from_uci("e1e2")]
    ann = F.annotate_pv(board, pv)
    assert ann[0]["san"] == "Kxe2"
    assert any("выигрывает" in t for t in ann[0]["tags"])


def test_winpct():
    assert cp_to_winpct(0) == pytest.approx(50)
    assert cp_to_winpct(500) > 85
    assert cp_to_winpct(-500) < 15
    assert grade(0, True) == "best"
    assert grade(5, False) == "good"
    assert grade(12, False) == "inaccuracy"
    assert grade(25, False) == "mistake"
    assert grade(40, False) == "blunder"


def test_validator_catches_invented_move():
    allowed = {"Nf3", "Bc4", "d3"}
    assert validator.violations("Сыграй Nf3, это точно.", allowed) == []
    assert validator.violations("Лучше было Qh5!", allowed) == ["Qh5"]
    assert validator.violations("посмотри на поле e4", allowed) == []


def test_validator_ignores_check_suffix():
    assert validator.violations("Лучше Bc4+", {"Bc4"}) == []


def test_overloaded_defender():
    # ладья d4 одна держит коней d2 и d5, обоих бьют чёрные пешки
    board = chess.Board("4k3/8/2p5/3N4/3R4/2p5/3N4/K7 w - - 0 1")
    over = F.overloaded_defenders(board, chess.WHITE)
    assert over and over[0]["square"] == "d4"
    assert len(over[0]["targets"]) == 2


def test_xray_through_blocker():
    # ферзь d8 «видит» ферзя d1 сквозь ладью d4
    board = chess.Board("3qk3/8/8/8/3R4/8/8/3QK3 w - - 0 1")
    x = F.xray_attacks(board, chess.WHITE)
    assert any("d8" in i["attacker"] and "d4" in i["through"] and "d1" in i["target"] for i in x)


def test_discovered_attack():
    board = chess.Board("3q1k2/8/8/8/8/8/3B4/3RK3 w - - 0 1")
    after = board.copy()
    after.push(board.parse_san("Bg5"))
    disc = F.discovered_attack(board, after, chess.WHITE)
    assert disc and "d1" in disc[0]["piece"]
    assert any("d8" in t for t in disc[0]["targets"])


def test_development_and_king_attack():
    board = chess.Board()
    assert F.development(board, chess.WHITE) == 0
    board.push_san("Nf3")
    assert F.development(board, chess.WHITE) == 1
    # ферзь d2 бьёт вокруг короля e1
    b = chess.Board("4k3/8/8/8/8/8/3q4/4K3 w - - 0 1")
    assert F.king_attackers(b, chess.WHITE) >= 1
    assert F.metrics(b, chess.WHITE)["king_attack"] >= 1


def test_openings_book():
    from coach import openings

    board = chess.Board()
    for m in ["e4", "e5", "Nf3", "Nc6", "Bb5"]:
        board.push_san(m)
    op = openings.lookup(board)
    assert op is not None
    assert op["eco"].startswith("C6")  # испанская партия
    assert "Ruy Lopez" in op["name"]


def test_openings_book_missing_or_broken_is_safe(tmp_path, monkeypatch):
    """Без базы (чистый клон/битый файл) lookup возвращает None, а не падает."""
    import json

    from coach import openings

    monkeypatch.setattr(openings, "_cache", None)
    monkeypatch.setattr(openings, "_DATA", tmp_path / "нет-такого.json")
    assert openings.lookup(chess.Board()) is None

    broken = tmp_path / "openings.json"
    broken.write_text("{это не json", encoding="utf-8")
    monkeypatch.setattr(openings, "_cache", None)
    monkeypatch.setattr(openings, "_DATA", broken)
    assert openings.lookup(chess.Board()) is None

    # не-словарь в файле тоже не должен ломать lookup
    broken.write_text(json.dumps(["не", "словарь"]), encoding="utf-8")
    monkeypatch.setattr(openings, "_cache", None)
    assert openings.lookup(chess.Board()) is None


def test_back_rank_weakness():
    # король g1 заперт своими фигурами, ладья e8 простреливает первую горизонталь
    trapped = chess.Board("k3r3/8/8/8/8/8/5PPP/5BKR w - - 0 1")
    assert F.king_safety(trapped, chess.WHITE)["back_rank"] is True
    # у короля g1 есть ходы на f1/h1 — это не слабость
    free = chess.Board("k5r1/8/8/8/8/8/5PPP/6K1 w - - 0 1")
    assert F.king_safety(free, chess.WHITE)["back_rank"] is False
    # дебютная позиция: король «заперт», но тяжёлые фигуры ещё не простреливают линию
    opening = chess.Board()
    assert F.king_safety(opening, chess.WHITE)["back_rank"] is False


def test_weak_squares():
    # король на g1, пешки f2/h2 стоят на 2-й горизонтали: поле g2 пешкой уже не прикрыть
    board = chess.Board("4k3/8/8/8/8/2P1PP2/5P1P/6K1 w - - 0 1")
    assert F.weak_squares(board, chess.WHITE) == ["f1", "g2", "h1"]
    # в начальной позиции дыр нет: пешки на соседних вертикалях ещё могут прикрыть центр
    start = chess.Board()
    assert F.weak_squares(start, chess.WHITE) == []
    assert F.weak_squares(start, chess.BLACK) == []


def test_bishop_pair():
    board = chess.Board("4k3/8/8/8/8/8/8/2B1KB2 w - - 0 1")
    assert F.bishop_pair(board, chess.WHITE) is True
    assert F.bishop_pair(board, chess.BLACK) is False
    assert F.bishop_pair(chess.Board(), chess.WHITE) is True


def test_rook_open_files():
    # ладья a1 закрыта своей пешкой a2, ладья h1 — на полуоткрытой линии (чёрная пешка h7)
    board = chess.Board("1r2k3/7p/8/8/8/8/P7/R3K2R w - - 0 1")
    assert F.rook_open_files(board, chess.WHITE) == ["h1"]
    assert F.rook_open_files(board, chess.BLACK) == ["b8"]


def test_passed_pawns_advanced():
    # e6 и h5 — проходные и продвинутые; e3/a2 у белых проходные, но ещё не продвинутые
    board = chess.Board("4k3/8/4P3/7p/8/4P3/P7/4K3 w - - 0 1")
    assert F.passed_pawns_advanced(board, chess.WHITE) == [{"square": "e6", "rank": 6}]
    assert F.passed_pawns_advanced(board, chess.BLACK) == [{"square": "h5", "rank": 5}]


def test_trapped_pieces():
    # слон h1 под ударом пешки g2, его единственное поле g2 бьёт пешка f3
    board = chess.Board("4k3/8/8/8/8/5p2/6p1/4K2B w - - 0 1")
    trapped = F.trapped_pieces(board, chess.WHITE)
    assert [t["square"] for t in trapped] == ["h1"]
    assert trapped[0]["safe_squares"] == []
    assert trapped[0]["safe_count"] == 0
    # конь a1 под ударом пешки b2: безопасно отступать можно только на b3
    board = chess.Board("4k3/8/8/8/8/1p6/1p6/N3K3 w - - 0 1")
    trapped = F.trapped_pieces(board, chess.WHITE)
    assert [t["square"] for t in trapped] == ["a1"]
    assert trapped[0]["safe_squares"] == ["b3"]
    assert trapped[0]["safe_count"] == 1
    # домашние фигуры на старте не под ударом — зажатыми не считаются
    assert F.trapped_pieces(chess.Board(), chess.WHITE) == []


def test_space_advantage():
    start = chess.Board()
    assert F.space_advantage(start, chess.WHITE) == 16
    assert F.space_advantage(start, chess.BLACK) == 16
    # a2 даёт 2 поля, e4 — 4 поля (потолок четвёртой своей горизонтали)
    board = chess.Board("4k3/8/8/8/4P3/8/P7/4K3 w - - 0 1")
    assert F.space_advantage(board, chess.WHITE) == 6
    board = chess.Board("4k3/p7/8/4p3/8/8/8/4K3 w - - 0 1")
    assert F.space_advantage(board, chess.BLACK) == 6
    # продвижение e2-e4 увеличивает пространство
    board = chess.Board()
    board.push_san("e4")
    assert F.space_advantage(board, chess.WHITE) == 18


def test_new_metrics_are_reported():
    board = chess.Board("4k3/8/4P3/7p/8/4P3/P7/4K3 w - - 0 1")
    m = F.metrics(board, chess.WHITE)
    for key in (
        "weak_squares",
        "bishop_pair",
        "rook_open_files",
        "passed_pawns_advanced",
        "trapped_pieces",
        "space_advantage",
    ):
        assert key in m
        assert key in F.LABELS
    assert m["passed_pawns_advanced"] == 1
    assert m["space_advantage"] == 6
    # diff_metrics показывает новые факторы: после e4 пространство выросло с 16 до 18
    before = F.metrics(chess.Board(), chess.WHITE)
    after_board = chess.Board()
    after_board.push_san("e4")
    diff = {d["factor"]: d for d in F.diff_metrics(before, F.metrics(after_board, chess.WHITE))}
    assert diff["пространство"]["before"] == 16
    assert diff["пространство"]["after"] == 18
    assert diff["пространство"]["delta"] == 2

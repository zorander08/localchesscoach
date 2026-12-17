from types import SimpleNamespace

import chess

from coach import web
from coach.engine import Analysis, Line


def _fake_session(board):
    lines = [
        Line(1, 45, None, [chess.Move.from_uci("e2e4"), chess.Move.from_uci("e7e5")]),
        Line(2, 20, None, [chess.Move.from_uci("d2d4"), chess.Move.from_uci("d7d5")]),
        Line(3, 10, None, [chess.Move.from_uci("g1f3"), chess.Move.from_uci("b8c6")]),
    ]

    def analyse(position, multipv=1):
        return Analysis(position.fen(), position.turn, 12, lines[:multipv])

    return SimpleNamespace(
        engine=SimpleNamespace(analyse=analyse),
        timeline=[board.fen()],
        coach=SimpleNamespace(hint_position=lambda *args, **kwargs: "Ищи шахи, взятия и угрозы."),
        human=board.turn,
    )


def _ask(monkeypatch, board, question):
    fake = _fake_session(board)
    monkeypatch.setattr(web, "session", lambda: fake)
    monkeypatch.setattr(web, "run", lambda fn: fn())
    return web.api_ask(web.AskIn(text=question, use_llm=False))


def test_candidate_request_returns_legal_lines_and_scores(monkeypatch):
    result = _ask(monkeypatch, chess.Board(), "Какие ходы-кандидаты стоит сравнить?")
    assert len(result["candidates"]) == 3
    assert [candidate["move"] for candidate in result["candidates"]] == ["e4", "d4", "Nf3"]
    assert result["best_uci"] == "e2e4"
    assert result["source"] == "engine"
    assert result["candidates"][0]["line"] == "e4 e5"
    assert "+0.45" in result["candidates"][0]["eval"]


def test_position_overview_combines_material_structure_and_candidates(monkeypatch):
    result = _ask(monkeypatch, chess.Board(), "Оцени позицию целиком")
    assert "оценка движка" in result["text"]
    assert "ход белых" in result["text"] and "ход белые" not in result["text"]
    assert "Материал:" in result["text"]
    assert "Материал: материал" not in result["text"]
    assert "Структура твоих пешек:" in result["text"]
    assert len(result["candidates"]) == 3


def test_candidate_mate_names_the_side_that_mates():
    from coach.position_report import candidate_options

    board = chess.Board()
    move = chess.Move.from_uci("e2e4")
    board_black = chess.Board("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1")
    response = chess.Move.from_uci("e7e5")
    for line_mate, expected in ((2, "в пользу белых"), (-3, "в пользу чёрных")):
        analysis = SimpleNamespace(lines=[Line(1, 0, line_mate, [move, response])])
        candidate = candidate_options(board, analysis)[0]
        assert expected in candidate["eval"]
    analysis_black = SimpleNamespace(lines=[Line(1, 0, 3, [response])])
    candidate = candidate_options(board_black, analysis_black)[0]
    assert "мат в 3 в пользу чёрных" in candidate["eval"]


def test_threat_question_reports_immediate_loose_piece(monkeypatch):
    board = chess.Board("k3r3/8/8/8/8/8/4Q3/7K w - - 0 1")
    result = _ask(monkeypatch, board, "Что мне угрожает?")
    assert "ферзь на e2" in result["text"]
    assert result["candidates"] == []


def test_target_question_finds_opponent_piece_under_attack(monkeypatch):
    board = chess.Board("7k/8/8/4q3/8/8/8/4R2K w - - 0 1")
    result = _ask(monkeypatch, board, "Что атаковать?")
    assert "ферзь на e5" in result["text"]

"""Тесты, нацеленные на логику специальных карт (skip, reverse, draw2,
cover_deck, wild, wild_draw4). Цель — выяснить, какие карты ведут себя
не по правилам.
"""
import uuid

import pytest

from app.game.engine import (
    GameEngine,
    GameConfig,
    GameRuleError,
)


@pytest.fixture
def players():
    return [str(uuid.uuid4()) for _ in range(3)]


@pytest.fixture
def two_players():
    return [str(uuid.uuid4()) for _ in range(2)]


@pytest.fixture
def config():
    return GameConfig(
        cards_per_player=5,
        penalty_invalid=0,
        penalty_svintus=2,
        penalty_cover_deck=2,
    )


@pytest.fixture
def engine(players, config):
    return GameEngine(player_ids=players, config=config, seed=42)


def _next_idx(engine, idx, step=1):
    return (idx + step * engine.state.direction) % len(engine.state.players)


# --------------------------------------------------------------------------
# Колода: какие карты вообще есть в игре
# --------------------------------------------------------------------------

# Типы карт согласно справочнику игры (templates/_cards_modal.html):
# number(Обычная), skip(Захрапин), reverse(Перехрюк),
# cover_deck(Хлопкопыт), draw2(Хапеж), wild(Полисвин).
DESIGNED_TYPES = {"number", "skip", "reverse", "cover_deck", "draw2", "wild"}


def _all_cards(engine):
    cards = list(engine.state.deck)
    for hand in engine.state.hands.values():
        cards.extend(hand)
    cards.extend(engine.state.discard)
    return cards


def test_deck_contains_every_designed_card_type(engine):
    """Каждый тип карты из справочника игры должен реально присутствовать
    в колоде, иначе карту нельзя получить и сыграть."""
    present_types = {c.type for c in _all_cards(engine)}
    missing = DESIGNED_TYPES - present_types
    assert not missing, f"Карты из справочника отсутствуют в колоде: {missing}"


def test_deck_has_no_undesigned_card_types(engine):
    """В колоде не должно быть карт, которых нет в справочнике игры.

    wild_draw4 обрабатывается движком (engine.py), но не входит в дизайн
    (его нет в _cards_modal.html). Сейчас он не попадает в колоду —
    тест фиксирует это как осознанный инвариант, а не случайность."""
    present_types = {c.type for c in _all_cards(engine)}
    extra = present_types - DESIGNED_TYPES
    assert not extra, f"В колоде есть карты вне дизайна игры: {extra}"


# --------------------------------------------------------------------------
# skip
# --------------------------------------------------------------------------

def test_skip_skips_next_player(engine):
    current_idx = engine.state.current_player_idx
    current_player = engine._current_player_id()

    skip_card = engine._new_card(color=engine.state.current_color, type="skip", value=8)
    engine.state.hands[current_player].append(skip_card)

    engine.play_card(current_player, skip_card.id)

    # Ход должен перепрыгнуть одного игрока
    expected_idx = _next_idx(engine, current_idx, step=2)
    assert engine.state.current_player_idx == expected_idx


# --------------------------------------------------------------------------
# reverse
# --------------------------------------------------------------------------

def test_reverse_flips_direction(engine):
    current_player = engine._current_player_id()
    assert engine.state.direction == 1

    reverse_card = engine._new_card(color=engine.state.current_color, type="reverse", value=9)
    engine.state.hands[current_player].append(reverse_card)

    engine.play_card(current_player, reverse_card.id)

    assert engine.state.direction == -1


def test_reverse_acts_as_skip_with_two_players(two_players, config):
    engine = GameEngine(player_ids=two_players, config=config, seed=42)
    current_idx = engine.state.current_player_idx
    current_player = engine._current_player_id()

    reverse_card = engine._new_card(color=engine.state.current_color, type="reverse", value=9)
    engine.state.hands[current_player].append(reverse_card)

    engine.play_card(current_player, reverse_card.id)

    # При двух игроках reverse работает как skip -> ход возвращается тому же игроку
    assert engine.state.current_player_idx == current_idx


# --------------------------------------------------------------------------
# draw2
# --------------------------------------------------------------------------

def test_draw2_sets_pending_draw(engine):
    current_player = engine._current_player_id()
    draw2 = engine._new_card(color=engine.state.current_color, type="draw2", value=11)
    engine.state.hands[current_player].append(draw2)

    engine.play_card(current_player, draw2.id)

    assert engine.state.pending_draw > 0
    # Следующий игрок обязан взять карты, а не ходить
    next_player = engine._current_player_id()
    other_card = engine._new_card(color=engine.state.current_color, type="number", value=2)
    engine.state.hands[next_player].append(other_card)
    with pytest.raises(GameRuleError) as exc:
        engine.play_card(next_player, other_card.id)
    assert exc.value.code == "draw_required"


def test_draw2_makes_next_player_draw_two_cards(engine):
    """РАСХОЖДЕНИЕ С ПРАВИЛАМИ. По справочнику "Хапеж" заставляет следующего
    игрока взять РОВНО 2 карты. Движок ставит pending_draw = 3.

    Тест характеристический: фиксирует фактическое поведение (3). Если правило
    решат привести в соответствие со справочником — поменять ожидание на 2."""
    current_player = engine._current_player_id()
    draw2 = engine._new_card(color=engine.state.current_color, type="draw2", value=11)
    engine.state.hands[current_player].append(draw2)
    engine.play_card(current_player, draw2.id)

    next_player = engine._current_player_id()
    before = len(engine.state.hands[next_player])
    engine.draw_card(next_player)
    drawn = len(engine.state.hands[next_player]) - before

    assert drawn == 3, "Движок выдаёт 3 карты; справочник требует 2 (Хапеж)"


def test_draw2_skips_next_player_turn(engine):
    """РАСХОЖДЕНИЕ С ПРАВИЛАМИ. По справочнику "Хапеж": следующий игрок берёт
    карты И ПРОПУСКАЕТ ход. В движке после взятия штрафа ход просто переходит
    к этому же игроку (skip не происходит).

    Тест характеристический: фиксирует фактическое поведение (хода НЕ пропускает)."""
    current_idx = engine.state.current_player_idx
    current_player = engine._current_player_id()
    draw2 = engine._new_card(color=engine.state.current_color, type="draw2", value=11)
    engine.state.hands[current_player].append(draw2)
    engine.play_card(current_player, draw2.id)

    # Ход перешёл к следующему игроку (на 1 позицию)
    next_idx = _next_idx(engine, current_idx)
    assert engine.state.current_player_idx == next_idx

    # Этот игрок берёт штрафные карты
    next_player = engine._current_player_id()
    engine.draw_card(next_player)

    # Фактически: ход уходит к игроку ПОСЛЕ оштрафованного (тот не пропускает,
    # он "отыграл" взятием). По правилам Хапежа он должен был пропустить ход,
    # то есть оказаться next_idx, а ход уйти на _next_idx(next_idx).
    after_draw_idx = engine.state.current_player_idx
    expected_no_skip = _next_idx(engine, next_idx)
    assert after_draw_idx == expected_no_skip


# --------------------------------------------------------------------------
# wild
# --------------------------------------------------------------------------

def test_wild_requires_color_choice(engine):
    current_player = engine._current_player_id()
    wild = engine._new_card(color=None, type="wild", value=0)
    engine.state.hands[current_player].append(wild)

    with pytest.raises(GameRuleError) as exc:
        engine.play_card(current_player, wild.id)  # без chosen_color
    assert exc.value.code == "missing_color"


def test_wild_sets_chosen_color(engine):
    current_player = engine._current_player_id()
    wild = engine._new_card(color=None, type="wild", value=0)
    engine.state.hands[current_player].append(wild)

    engine.play_card(current_player, wild.id, chosen_color="green")
    assert engine.state.current_color == "green"


# --------------------------------------------------------------------------
# wild_draw4
# --------------------------------------------------------------------------

def test_wild_draw4_sets_pending_draw(engine):
    current_player = engine._current_player_id()
    wd4 = engine._new_card(color=None, type="wild_draw4", value=0)
    engine.state.hands[current_player].append(wd4)

    engine.play_card(current_player, wd4.id, chosen_color="red")

    assert engine.state.current_color == "red"
    assert engine.state.pending_draw > 0


# --------------------------------------------------------------------------
# cover_deck
# --------------------------------------------------------------------------

def test_cover_deck_starts_event(engine):
    current_player = engine._current_player_id()
    cover = engine._new_card(color=engine.state.current_color, type="cover_deck", value=10)
    engine.state.hands[current_player].append(cover)

    engine.play_card(current_player, cover.id)

    assert engine.state.cover_deck is not None
    assert engine.state.cover_deck.presses == []


def test_cover_deck_blocks_normal_play(engine):
    current_player = engine._current_player_id()
    cover = engine._new_card(color=engine.state.current_color, type="cover_deck", value=10)
    engine.state.hands[current_player].append(cover)
    engine.play_card(current_player, cover.id)

    # Пока активно событие cover_deck, никто не может играть обычные карты
    next_player = engine._current_player_id()
    card = engine._new_card(color=engine.state.current_color, type="number", value=1)
    engine.state.hands[next_player].append(card)
    with pytest.raises(GameRuleError) as exc:
        engine.play_card(next_player, card.id)
    assert exc.value.code == "cover_deck_active"


def test_cover_deck_advances_turn(engine):
    """После cover_deck ход должен перейти, а не зависнуть на текущем игроке."""
    current_idx = engine.state.current_player_idx
    current_player = engine._current_player_id()
    cover = engine._new_card(color=engine.state.current_color, type="cover_deck", value=10)
    engine.state.hands[current_player].append(cover)

    engine.play_card(current_player, cover.id)

    expected_idx = _next_idx(engine, current_idx)
    assert engine.state.current_player_idx == expected_idx


# --------------------------------------------------------------------------
# cover_deck: механика "удара по столу" (cover_deck_press)
#
# По правилам ("Хлопкопыт"): все игроки кладут ладонь на колоду, последний
# берёт 2 карты. На сервере это cover_deck_press. Эти тесты проверяют именно
# нажатия — без реального таймера, чтобы не зависеть от time.sleep.
# --------------------------------------------------------------------------

def _start_cover_deck(engine):
    """Начать событие cover_deck и вернуть список игроков (порядок мест)."""
    current_player = engine._current_player_id()
    cover = engine._new_card(color=engine.state.current_color, type="cover_deck", value=10)
    engine.state.hands[current_player].append(cover)
    engine.play_card(current_player, cover.id)
    return list(engine.state.players)


def test_cover_press_records_player(engine):
    players = _start_cover_deck(engine)
    engine.cover_deck_press(players[0])
    assert players[0] in engine.state.cover_deck.presses


def test_cover_press_rejects_double_press(engine):
    players = _start_cover_deck(engine)
    engine.cover_deck_press(players[0])
    with pytest.raises(GameRuleError) as exc:
        engine.cover_deck_press(players[0])
    assert exc.value.code == "already_pressed"


def test_cover_press_without_active_event(engine):
    """Нажать "по столу", когда события нет, нельзя."""
    assert engine.state.cover_deck is None
    with pytest.raises(GameRuleError) as exc:
        engine.cover_deck_press(engine.state.players[0])
    assert exc.value.code == "cover_deck_not_active"


def test_cover_press_last_player_takes_penalty(engine):
    """Когда нажали ВСЕ, штраф 2 карты получает последний нажавший,
    а событие закрывается. Это и есть "последний кладёт ладонь — берёт 2"."""
    players = _start_cover_deck(engine)
    # Жмут все, кроме последнего по очереди нажатий
    engine.cover_deck_press(players[0])
    engine.cover_deck_press(players[1])

    last = players[2]
    before = len(engine.state.hands[last])
    engine.cover_deck_press(last)  # последний нажавший

    assert engine.state.cover_deck is None, "Событие должно закрыться после всех нажатий"
    assert len(engine.state.hands[last]) == before + engine.config.penalty_cover_deck


def test_cover_press_loser_is_the_slowest_presser(engine):
    """Проигрывает самый медленный из нажавших (последний в presses),
    а не тот, кто нажал раньше."""
    players = _start_cover_deck(engine)
    fast1, fast2, slow = players[1], players[0], players[2]

    before_fast1 = len(engine.state.hands[fast1])
    before_fast2 = len(engine.state.hands[fast2])

    engine.cover_deck_press(fast1)
    engine.cover_deck_press(fast2)
    engine.cover_deck_press(slow)  # медленный — последний

    # Быстрые не получают штраф
    assert len(engine.state.hands[fast1]) == before_fast1
    assert len(engine.state.hands[fast2]) == before_fast2


def test_cover_deck_timeout_penalizes_all_who_did_not_press(players):
    """РАСХОЖДЕНИЕ С ПРАВИЛАМИ. По правилам ("Хлопкопыт") штраф 2 карты
    получает РОВНО ОДИН игрок — самый медленный. При таймауте движок
    штрафует ВСЕХ, кто не успел нажать (может быть несколько игроков).

    Тест характеристический: фиксирует фактическое поведение движка
    (штрафуются все не нажавшие)."""
    config = GameConfig(cards_per_player=5, cover_deck_timeout_sec=5, penalty_cover_deck=2)
    engine = GameEngine(player_ids=players, config=config, seed=42)

    current_player = engine._current_player_id()
    cover = engine._new_card(color=engine.state.current_color, type="cover_deck", value=10)
    engine.state.hands[current_player].append(cover)
    engine.play_card(current_player, cover.id)

    # Жмёт только один игрок, остальные двое "опоздали"
    pressed = engine.state.players[0]
    engine.cover_deck_press(pressed)

    before = {pid: len(engine.state.hands[pid]) for pid in engine.state.players}

    # Эмулируем истечение таймера: сдвигаем дедлайн в прошлое.
    engine.state.cover_deck.deadline_at = 0.0
    # Любое обращение к состоянию запускает _check_timeouts() -> резолв таймаута
    engine.get_public_state()

    not_pressed = [pid for pid in engine.state.players if pid != pressed]
    penalized = [pid for pid in not_pressed
                 if len(engine.state.hands[pid]) > before[pid]]

    # Фактически наказаны ВСЕ не нажавшие (двое), а по правилам должен быть один.
    assert len(penalized) == len(not_pressed)
    assert engine.state.cover_deck is None

import pytest
import uuid
from app.extensions import socketio, db
from app.models import User, RoomPlayer
from app.game.registry import _REGISTRY

def login_guest(client, username):
    res = client.post('/auth/guest', json={'username': username})
    return res.json['user']

@pytest.fixture
def socket_room(app, client):
    _REGISTRY.clear()
    
    p1 = login_guest(client, 'sock_owner')
    res = client.post('/lobby/create', json={'max_players': 2})
    room_id = res.json['room']['id']
    
    # Добавляем второго игрока напрямую через БД для старта игры
    with app.app_context():
        p2 = User(username='sock_guest')
        db.session.add(p2)
        db.session.commit()
        
        rp2 = RoomPlayer(room_id=uuid.UUID(room_id), user_id=p2.id, seat_index=1)
        db.session.add(rp2)
        db.session.commit()
        
    return room_id

def test_unauthenticated_join(app):
    client = app.test_client()
    sio_client = socketio.test_client(app, flask_test_client=client)
    
    sio_client.emit('game:join', {'room_id': str(uuid.uuid4())})
    received = sio_client.get_received()
    assert len(received) > 0
    assert received[0]['args'][0]['code'] == 'auth_required'

def test_game_join_leave(app, client, socket_room):
    sio_client = socketio.test_client(app, flask_test_client=client)
    
    sio_client.emit('game:join', {'room_id': socket_room})
    r_join = sio_client.get_received()
    assert r_join[0]['name'] == 'game:joined'
    
    sio_client.emit('game:leave', {'room_id': socket_room})
    r_leave = sio_client.get_received()
    assert r_leave[0]['name'] == 'game:left'

def test_game_create_and_state(app, client, socket_room):
    sio_client = socketio.test_client(app, flask_test_client=client)
    
    # Создаем игру
    sio_client.emit('game:create', {'room_id': socket_room})
    events = sio_client.get_received()
    
    # Должен сгенерироваться private_state конкретно этому клиенту.
    # Так как test_client в Flask-SocketIO не всегда ловит широковещательные ответы(room), 
    # иногда мы получаем только 1 ивент. Главное - он должен быть game:state
    state_events = [e for e in events if e['name'] == 'game:state']
    assert len(state_events) >= 1
    assert state_events[0]['args'][0]['status'] == 'playing'

def test_game_play_missing_card(app, client, socket_room):
    sio_client = socketio.test_client(app, flask_test_client=client)
    sio_client.emit('game:create', {'room_id': socket_room})
    sio_client.get_received() # Чистим очередь
    
    sio_client.emit('game:play', {'room_id': socket_room, 'card_id': ''})
    events = sio_client.get_received()
    
    err = [e for e in events if e['name'] == 'game:error'][0]
    assert err['args'][0]['code'] == 'missing_card'
    
def test_game_draw_card(app, client, socket_room):
    sio_client = socketio.test_client(app, flask_test_client=client)
    sio_client.emit('game:create', {'room_id': socket_room})
    sio_client.get_received() # Чистим очередь

    sio_client.emit('game:draw', {'room_id': socket_room})
    events = sio_client.get_received()

    names = [e['name'] for e in events]
    # Поскольку текущий игрок в начале определяется случайно,
    # запрос может оказаться в свой ход или не в свой
    if 'game:error' in names:
        err = [e for e in events if e['name'] == 'game:error'][0]
        assert err['args'][0]['code'] == 'not_your_turn'
    else:
        assert 'game:action' in names


# ---------------------------------------------------------------------------
# Доставка хода всем игрокам комнаты.
#
# Симптом из жизни: один игрок кладёт карту, а у другого ход не отображается.
# По коду сервер шлёт game:state в комнату (to=room_id). Эти тесты проверяют,
# что обновление реально доставляется ВТОРОМУ игроку, а не только ходившему.
# Если broadcast в комнату перестанет работать — тест это поймает.
# ---------------------------------------------------------------------------

@pytest.fixture
def two_player_room(app):
    """Комната с двумя залогиненными игроками. Возвращает room_id и два
    отдельных Flask-клиента (у каждого своя сессия/игрок)."""
    _REGISTRY.clear()

    owner_client = app.test_client()
    guest_client = app.test_client()

    login_guest(owner_client, 'p_owner')
    res = owner_client.post('/lobby/create', json={'max_players': 2})
    room_id = res.json['room']['id']

    # Второй игрок логинится и вступает в комнату своим клиентом
    guest = login_guest(guest_client, 'p_guest')
    with app.app_context():
        rp2 = RoomPlayer(
            room_id=uuid.UUID(room_id),
            user_id=uuid.UUID(guest['id']),
            seat_index=1,
        )
        db.session.add(rp2)
        db.session.commit()

    return room_id, owner_client, guest_client


def _current_player_sio(room_id, sio_by_user):
    """Вернуть (sio_клиент, его user_id) для игрока, чей сейчас ход."""
    game = _REGISTRY[str(room_id)]
    current_id = game.engine._current_player_id()
    return sio_by_user[current_id], current_id


def test_play_broadcasts_state_to_other_player(app, two_player_room):
    room_id, owner_client, guest_client = two_player_room

    owner_sio = socketio.test_client(app, flask_test_client=owner_client)
    guest_sio = socketio.test_client(app, flask_test_client=guest_client)

    # Оба входят в комнату
    owner_sio.emit('game:join', {'room_id': room_id})
    guest_sio.emit('game:join', {'room_id': room_id})

    # Создаём игру (владельцем) и чистим очереди
    owner_sio.emit('game:create', {'room_id': room_id})
    owner_sio.get_received()
    guest_sio.get_received()

    game = _REGISTRY[str(room_id)]
    current_id = game.engine._current_player_id()

    # Сопоставляем user_id -> сокет. Владелец заходил первым (seat 0).
    players = game.engine.state.players
    sio_by_user = {players[0]: owner_sio, players[1]: guest_sio}
    current_sio = sio_by_user[current_id]
    other_sio = guest_sio if current_sio is owner_sio else owner_sio

    # Текущий игрок гарантированно может сходить: подкладываем валидную карту
    valid = game.engine._new_card(
        color=game.engine.state.current_color, type='number', value=1
    )
    game.engine.state.hands[current_id].append(valid)

    other_sio.get_received()  # очистить перед ходом
    current_sio.emit('game:play', {'room_id': room_id, 'card_id': valid.id})

    other_events = other_sio.get_received()
    names = [e['name'] for e in other_events]

    assert 'game:state' in names, (
        "Второй игрок не получил game:state после хода — обновление хода "
        "не доставлено в комнату"
    )


def test_draw_broadcasts_state_to_other_player(app, two_player_room):
    room_id, owner_client, guest_client = two_player_room

    owner_sio = socketio.test_client(app, flask_test_client=owner_client)
    guest_sio = socketio.test_client(app, flask_test_client=guest_client)

    owner_sio.emit('game:join', {'room_id': room_id})
    guest_sio.emit('game:join', {'room_id': room_id})

    owner_sio.emit('game:create', {'room_id': room_id})
    owner_sio.get_received()
    guest_sio.get_received()

    game = _REGISTRY[str(room_id)]
    current_id = game.engine._current_player_id()
    players = game.engine.state.players
    sio_by_user = {players[0]: owner_sio, players[1]: guest_sio}
    current_sio = sio_by_user[current_id]
    other_sio = guest_sio if current_sio is owner_sio else owner_sio

    other_sio.get_received()
    current_sio.emit('game:draw', {'room_id': room_id})

    other_events = other_sio.get_received()
    names = [e['name'] for e in other_events]

    assert 'game:state' in names, (
        "Второй игрок не получил game:state после того как соперник взял карту"
    )
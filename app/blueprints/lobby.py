import random
import string
import uuid

from flask import Blueprint, redirect, render_template, request, url_for
from flask_login import current_user, login_user, logout_user

from app.extensions import db
from app.game.registry import get_game
from app.game.service import GameServiceError, create_game_for_room, get_game_or_error
from app.models import Room, RoomPlayer, User


lobby_bp = Blueprint('lobby', __name__)


@lobby_bp.route('/', methods=['GET'])
def lobby_index():
    return {'status': 'lobby module in development'}


def get_max_players_from_form(default=6):
    try:
        max_players = int(request.form.get('max_players', default))
    except (TypeError, ValueError):
        return default

    return min(max(max_players, 2), 6)


def _json_error(message, status_code=400):
    return {'error': message}, status_code


def _get_request_data():
    data = request.get_json(silent=True)

    if data is None:
        data = request.form.to_dict()

    return data or {}


def _parse_bool(value, default=False):
    if value is None:
        return default

    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        return value.strip().lower() in {'1', 'true', 'yes', 'y'}

    return bool(value)


def _is_json_request():
    return request.is_json or request.headers.get('Accept') == 'application/json'


def _unique_invite_code(length=8):
    alphabet = string.ascii_uppercase + string.digits

    while True:
        code = ''.join(random.choice(alphabet) for _ in range(length))

        if Room.query.filter_by(invite_code=code).first() is None:
            return code


def _unique_guest_username(base='guest'):
    base = (base or 'guest').strip()[:45] or 'guest'
    suffix = uuid.uuid4().hex[:6]
    candidate = f"{base}-{suffix}"

    while User.query.filter_by(username=candidate).first() is not None:
        suffix = uuid.uuid4().hex[:6]
        candidate = f"{base}-{suffix}"

    return candidate


def _ensure_guest_user(base_username='guest'):
    if current_user.is_authenticated:
        return current_user

    username = _unique_guest_username(base_username)

    user = User(username=username, is_guest=True)
    db.session.add(user)
    db.session.commit()

    login_user(user)

    return user


def _room_counts(room_id):
    players_count = RoomPlayer.query.filter_by(room_id=room_id).count()
    ready_count = RoomPlayer.query.filter_by(room_id=room_id, is_ready=True).count()

    return players_count, ready_count


def _room_payload(room, players_count=None, ready_count=None):
    if players_count is None or ready_count is None:
        players_count, ready_count = _room_counts(room.id)

    return {
        'id': str(room.id),
        'owner_id': str(room.owner_id),
        'invite_code': room.invite_code,
        'status': room.status,
        'max_players': room.max_players,
        'players_count': players_count,
        'ready_count': ready_count,
        'is_private': room.is_private
    }


def _room_seats(room):
    members = (
        RoomPlayer.query
        .filter_by(room_id=room.id)
        .order_by(RoomPlayer.seat_index)
        .all()
    )

    members_by_seat = {member.seat_index: member for member in members}

    user_ids = [member.user_id for member in members]
    users_by_id = {}

    if user_ids:
        users = User.query.filter(User.id.in_(user_ids)).all()
        users_by_id = {user.id: user for user in users}

    seats = []

    for seat_index in range(room.max_players):
        member = members_by_seat.get(seat_index)

        if member is None:
            seats.append({
                'seat_index': seat_index,
                'user_id': None,
                'is_empty': True,
                'name': None,
                'is_owner': False,
                'is_current': False,
                'is_ready': False,
            })
            continue

        user = users_by_id.get(member.user_id)

        seats.append({
            'seat_index': seat_index,
            'user_id': member.user_id,
            'is_empty': False,
            'name': user.display_label if user else 'Игрок',
            'avatar_url': user.avatar_url if user else None,
            'is_owner': member.user_id == room.owner_id,
            'is_current': current_user.is_authenticated and member.user_id == current_user.id,
            'is_ready': member.is_ready,
        })

    return seats


def _room_active_players(room):
    seats = _room_seats(room)
    game = get_game(str(room.id))
    hand_counts = {}
    turn_player_id = None

    if game is None and room.status == 'playing':
        try:
            game = get_game_or_error(room.id)
        except GameServiceError:
            game = None

    if game is not None:
        state = game.get_state()
        turn_player_id = state.get('current_player_id')
        hand_counts = {
            player['id']: player['hand_count']
            for player in state.get('players', [])
        }

    players = []

    for seat in seats:
        if seat['is_empty']:
            continue

        player_id = str(seat.get('user_id', ''))
        players.append({
            **seat,
            'id': player_id,
            'cards': hand_counts.get(player_id, 8),
            'is_turn': player_id == turn_player_id,
        })

    return players


def _arrange_opponents(opponents_ordered):
    """Разложить оппонентов (в порядке хода от текущего игрока) по местам
    за столом: справа — следующий ходящий, слева — последний перед нами,
    сверху — остальные слева направо в порядке хода.

    Возвращает (top_players, left_player, right_player).
    """
    opponents = list(opponents_ordered)
    count = len(opponents)

    if count == 0:
        return [], None, None
    if count == 1:
        # Единственный оппонент — напротив, ставим сверху по центру.
        return opponents, None, None
    if count == 2:
        # Один справа (следующий), один слева (предыдущий).
        return [], opponents[1], opponents[0]

    # 3+ оппонентов: следующий справа, последний слева, середина сверху.
    right_player = opponents[0]
    left_player = opponents[-1]
    middle = opponents[1:-1]
    # Верхняя дуга читается слева направо в порядке хода, поэтому
    # разворачиваем середину: ближайший к left — слева, к right — справа.
    top_players = list(reversed(middle))[:3]
    return top_players, left_player, right_player


def _release_finished_membership():
    """Если игрок числится в завершённой комнате — выходит из неё и
    подчищает игру из реестра, чтобы можно было начать новую партию."""
    membership = RoomPlayer.query.filter_by(user_id=current_user.id).first()

    if membership is None:
        return

    room = db.session.get(Room, membership.room_id)

    if room is None or room.status != 'finished':
        return

    from app.game.registry import remove_game

    room_id = room.id
    db.session.delete(membership)
    db.session.flush()

    remaining = RoomPlayer.query.filter_by(room_id=room_id).count()

    if remaining == 0:
        # Последний игрок ушёл — удаляем комнату и игру целиком.
        remove_game(str(room_id))
        room_to_delete = db.session.get(Room, room_id)
        if room_to_delete is not None:
            db.session.delete(room_to_delete)

    db.session.commit()


def _create_room_for_current_user(max_players=6, is_private=False):
    # Освобождаем игрока от завершённой партии перед созданием новой.
    _release_finished_membership()

    existing_membership = RoomPlayer.query.filter_by(user_id=current_user.id).first()

    if existing_membership is not None:
        existing_room = db.session.get(Room, existing_membership.room_id)

        if existing_room is not None:
            return existing_room, False

    room = Room(
        owner_id=current_user.id,
        invite_code=_unique_invite_code(),
        status='waiting',
        max_players=max_players,
        is_private=is_private
    )

    db.session.add(room)
    db.session.flush()

    owner_member = RoomPlayer(
        room_id=room.id,
        user_id=current_user.id,
        seat_index=0
    )

    db.session.add(owner_member)
    db.session.commit()

    return room, True


def _cleanup_guest_users_if_unused(user_ids, current_user_id):
    guest_logged_out = False

    for user_id in set(user_ids):
        user = db.session.get(User, user_id)

        if user is None or not getattr(user, 'is_guest', False):
            continue

        active_memberships = RoomPlayer.query.filter_by(user_id=user.id).count()

        if active_memberships > 0:
            continue

        if user.id == current_user_id:
            guest_logged_out = True

        db.session.delete(user)

    if guest_logged_out:
        logout_user()

    return guest_logged_out


def _leave_current_room(room_id_raw=''):
    query = RoomPlayer.query.filter_by(user_id=current_user.id)

    if room_id_raw:
        try:
            room_uuid = uuid.UUID(room_id_raw)
        except ValueError:
            return None, 'invalid room_id', 400

        query = query.filter_by(room_id=room_uuid)

    membership = query.first()

    if membership is None:
        return None, 'user is not in a room', 404

    user = current_user._get_current_object()
    room = db.session.get(Room, membership.room_id)
    cleanup_user_ids = [user.id]

    if room is not None and room.status == 'waiting' and room.owner_id == user.id:
        cleanup_user_ids = [
            member.user_id
            for member in RoomPlayer.query.filter_by(room_id=room.id).all()
        ]
        RoomPlayer.query.filter_by(room_id=room.id).delete(synchronize_session=False)
        db.session.delete(room)
    else:
        room_id = membership.room_id

        db.session.delete(membership)
        db.session.flush()

        remaining = RoomPlayer.query.filter_by(room_id=room_id).count()

        if remaining == 0 and room is not None:
            db.session.delete(room)

        if room is not None and room.status == 'playing':
            from app.game.registry import get_game
            from app.game.service import finalize_room_if_finished

            game = get_game(str(room.id))
            if game is not None and user.id:
                game.remove_player(str(user.id))
                finalize_room_if_finished(room.id, game)

    db.session.flush()
    guest_logged_out = _cleanup_guest_users_if_unused(cleanup_user_ids, user.id)
    db.session.commit()

    return {'guest_logged_out': guest_logged_out}, None, 200


@lobby_bp.route('/create', methods=['GET', 'POST'])
def create_game():
    max_players = 6

    if request.method == 'POST':
        if _is_json_request():
            if not current_user.is_authenticated:
                return _json_error('authentication required', 401)

            data = _get_request_data()
            max_players = data.get('max_players', 6)

            try:
                max_players = int(max_players)
            except (TypeError, ValueError):
                return _json_error('max_players must be an integer')

            if max_players < 2 or max_players > 6:
                return _json_error('max_players must be between 2 and 6')

            is_private = _parse_bool(data.get('is_private'), default=False)

            existing_membership = RoomPlayer.query.filter_by(user_id=current_user.id).first()

            if existing_membership is not None:
                return _json_error('user already in a room', 409)

            room, _ = _create_room_for_current_user(
                max_players=max_players,
                is_private=is_private
            )

            return {
                'status': 'ok',
                'room': _room_payload(room)
            }, 201

        _ensure_guest_user()
        _release_finished_membership()

        existing_membership = RoomPlayer.query.filter_by(user_id=current_user.id).first()
        room = None

        if existing_membership is not None:
            room = db.session.get(Room, existing_membership.room_id)

        if room is None:
            room, _ = _create_room_for_current_user(
                max_players=6,
                is_private=False
            )

        players_count, ready_count = _room_counts(room.id)
        seats = _room_seats(room)

        if room.owner_id != current_user.id:
            return render_template(
                'create_game.html',
                creator_name=current_user.username,
                invite_code=room.invite_code,
                max_players=room.max_players,
                room=room,
                seats=seats,
                players_count=players_count,
                ready_count=ready_count,
                start_error='Начать игру может только создатель комнаты.',
            ), 403

        if players_count < 2:
            return render_template(
                'create_game.html',
                creator_name=current_user.username,
                invite_code=room.invite_code,
                max_players=room.max_players,
                room=room,
                seats=seats,
                players_count=players_count,
                ready_count=ready_count,
                start_error='Нельзя начать игру одному. Нужен минимум 2 игрока.',
            ), 400

        try:
            create_game_for_room(room.id, starter_id=current_user.id)
        except GameServiceError as error:
            if error.code != 'game_exists':
                return render_template(
                    'create_game.html',
                    creator_name=current_user.username,
                    invite_code=room.invite_code,
                    max_players=room.max_players,
                    room=room,
                    seats=seats,
                    players_count=players_count,
                    ready_count=ready_count,
                    start_error=error.args[0],
                ), error.status_code

        return redirect(url_for('lobby.game_table', room_id=str(room.id)))

    _ensure_guest_user()
    _release_finished_membership()

    existing_membership = RoomPlayer.query.filter_by(user_id=current_user.id).first()
    room = None

    if existing_membership is not None:
        room = db.session.get(Room, existing_membership.room_id)

    if room is None:
        room, _ = _create_room_for_current_user(
            max_players=6,
            is_private=False
        )

    seats = _room_seats(room)
    players_count, ready_count = _room_counts(room.id)

    return render_template(
        'create_game.html',
        creator_name=current_user.username,
        invite_code=room.invite_code,
        max_players=room.max_players,
        room=room,
        seats=seats,
        players_count=players_count,
        ready_count=ready_count,
        start_error=None,
    )


@lobby_bp.route('/join', methods=['GET', 'POST'])
def join_game():
    lobby_id = ''
    nickname = ''
    error = None

    if request.method == 'POST':
        if _is_json_request():
            if not current_user.is_authenticated:
                return _json_error('authentication required', 401)

            data = _get_request_data()
            room_id_raw = (data.get('room_id') or '').strip()
            invite_code = (data.get('invite_code') or '').strip().upper()

            if not room_id_raw and not invite_code:
                return _json_error('room_id or invite_code is required')

            room = None

            if invite_code:
                room = Room.query.filter_by(invite_code=invite_code).first()

            if room is None and room_id_raw:
                try:
                    room_uuid = uuid.UUID(room_id_raw)
                except ValueError:
                    return _json_error('invalid room_id')

                room = db.session.get(Room, room_uuid)

            if room is None:
                return _json_error('room not found', 404)

            if room.is_private and not invite_code:
                return _json_error('invite_code required for private room', 403)

            if room.status != 'waiting':
                return _json_error('room is not accepting players', 409)

            existing_membership = RoomPlayer.query.filter_by(user_id=current_user.id).first()

            if existing_membership is not None:
                if existing_membership.room_id == room.id:
                    return {
                        'status': 'ok',
                        'room': _room_payload(room)
                    }

                return _json_error('user already in a room', 409)

            current_players = RoomPlayer.query.filter_by(room_id=room.id).all()

            if len(current_players) >= room.max_players:
                return _json_error('room is full', 409)

            used_seats = {player.seat_index for player in current_players}
            seat_index = next(index for index in range(room.max_players) if index not in used_seats)

            member = RoomPlayer(
                room_id=room.id,
                user_id=current_user.id,
                seat_index=seat_index
            )

            db.session.add(member)
            db.session.commit()

            return {
                'status': 'ok',
                'room': _room_payload(room)
            }

        lobby_id = request.form.get('lobby_id', '').strip()
        nickname = request.form.get('nickname', '').strip()

        if not lobby_id:
            error = 'Укажите ID лобби'
        else:
            room = None

            invite_code = lobby_id.upper()
            room = Room.query.filter_by(invite_code=invite_code).first()

            if room is None:
                try:
                    room_uuid = uuid.UUID(lobby_id)
                    room = db.session.get(Room, room_uuid)
                except ValueError:
                    room = None

            if room is None:
                error = 'Комната не найдена'
            elif room.status != 'waiting':
                error = 'Комната уже недоступна'
            else:
                _ensure_guest_user(nickname or 'guest')

                existing_membership = RoomPlayer.query.filter_by(user_id=current_user.id).first()

                if existing_membership is not None:
                    if existing_membership.room_id == room.id:
                        return redirect(url_for('lobby.create_game'))

                    error = 'Вы уже находитесь в другой комнате'
                else:
                    current_players = RoomPlayer.query.filter_by(room_id=room.id).all()

                    if len(current_players) >= room.max_players:
                        error = 'Комната заполнена'
                    else:
                        used_seats = {player.seat_index for player in current_players}
                        seat_index = next(index for index in range(room.max_players) if index not in used_seats)

                        member = RoomPlayer(
                            room_id=room.id,
                            user_id=current_user.id,
                            seat_index=seat_index
                        )

                        db.session.add(member)
                        db.session.commit()

                        return redirect(url_for('lobby.create_game'))

    return render_template(
        'join_game.html',
        lobby_id=lobby_id,
        nickname=nickname,
        error=error,
    )


@lobby_bp.route('/game', methods=['GET'])
def game_table():
    room = None
    room_id_raw = (request.args.get('room_id') or '').strip()

    if room_id_raw:
        try:
            room_uuid = uuid.UUID(room_id_raw)
            room = db.session.get(Room, room_uuid)
        except ValueError:
            room = None

    if room is None:
        return redirect(url_for('lobby.create_game'))

    if room.status == 'waiting':
        return redirect(url_for('lobby.create_game'))

    if room.status == 'finished':
        return redirect(url_for('lobby.game_result', room_id=str(room.id)))

    players = _room_active_players(room)
    current_player = None

    if current_user.is_authenticated:
        current_player = next(
            (player for player in players if player['user_id'] == current_user.id),
            None
        )

    if current_player is None and players:
        current_player = players[0]

    # Determine the ordered list of players around the table based on the
    # game's turn order, starting with the current player.
    game = get_game(str(room.id))
    game_player_ids = None

    if game is not None:
        game_state = game.get_state()
        game_player_ids = [p['id'] for p in game_state.get('players', [])]

    # Build a list of opponents ordered in turn order, starting with the
    # player who moves right after the current player.
    if game_player_ids and current_player:
        # Map all players by id for quick lookup.
        players_by_id = {player['id']: player for player in players}
        # Get the turn-order list of ids.
        ordered_ids = game_player_ids
        current_id = str(current_player.get('user_id', ''))
        # Rotate the list so current player is first.
        try:
            current_idx = ordered_ids.index(current_id)
        except ValueError:
            current_idx = 0
        rotated_ids = ordered_ids[current_idx:] + ordered_ids[:current_idx]
        # Remove the current player, keep only opponents in turn order.
        opponents_ordered = [
            players_by_id[pid]
            for pid in rotated_ids[1:]
            if pid in players_by_id
        ]
    else:
        opponents_ordered = [
            player
            for player in players
            if current_player is None or player['user_id'] != current_player['user_id']
        ]

    # Распределяем оппонентов по местам за столом так, чтобы порядок хода
    # читался естественно по кругу. Текущий игрок сидит внизу. Ход идёт по
    # часовой стрелке: следующий — справа, затем по верхней дуге слева
    # направо, и последний перед нами — слева.
    top_players, left_player, right_player = _arrange_opponents(opponents_ordered)

    return render_template(
        'lobby.html',
        room=room,
        current_player=current_player,
        top_players=top_players,
        left_player=left_player,
        right_player=right_player,
        player_names={player['id']: player['name'] for player in players},
        result_url=url_for('lobby.game_result', room_id=str(room.id)),
    )


@lobby_bp.route('/profile', methods=['GET'])
def profile_page():
    from app.models import User
    user = current_user._get_current_object() if current_user.is_authenticated else None
    created_at = user.created_at.strftime('%d.%m.%Y') if user and user.created_at else '—'
    return render_template('profile.html', user=user, created_at=created_at)

@lobby_bp.route('/result', methods=['GET'])
def game_result():
    room_id_raw = (request.args.get('room_id') or '').strip()

    try:
        room_id = uuid.UUID(room_id_raw)
    except ValueError:
        return redirect(url_for('index'))

    room = db.session.get(Room, room_id)
    game = get_game(str(room_id))

    if room is None or game is None:
        return redirect(url_for('index'))

    state = game.get_state()
    winner_id = state.get('winner_id')
    winner_name = state.get('winner_name') or 'Победитель'

    # Аватары игроков по id (из посадки за столом).
    avatars_by_id = {
        player['id']: player.get('avatar_url')
        for player in _room_active_players(room)
    }
    winner_avatar = avatars_by_id.get(winner_id)

    # Победитель забирает очки за чужие карты => больше очков = выше место.
    # Победитель всегда первым, далее по убыванию очков, при равенстве —
    # по числу оставшихся карт (меньше — выше).
    ordered_players = sorted(
        state.get('players', []),
        key=lambda player: (
            0 if player['id'] == winner_id else 1,
            -player.get('score', 0),
            player.get('hand_count', 0),
        )
    )

    results = []

    for index, player in enumerate(ordered_players, start=1):
        results.append({
            'place': index,
            'name': player.get('name', 'Игрок'),
            'cards': player.get('hand_count', 0),
            'score': player.get('score', 0),
            'avatar_url': avatars_by_id.get(player['id']),
        })

    return render_template(
        'game_result.html',
        winner_name=winner_name,
        winner_avatar=winner_avatar,
        results=results,
    )


@lobby_bp.route('/status', methods=['GET'])
def room_status():
    if not current_user.is_authenticated:
        return _json_error('authentication required', 401)

    room_id_raw = (request.args.get('room_id') or '').strip()

    if not room_id_raw:
        membership = RoomPlayer.query.filter_by(user_id=current_user.id).first()
        room_id = membership.room_id if membership is not None else None
    else:
        try:
            room_id = uuid.UUID(room_id_raw)
        except ValueError:
            return _json_error('invalid room_id')

    if room_id is None:
        return _json_error('user is not in a room', 404)

    membership = RoomPlayer.query.filter_by(room_id=room_id, user_id=current_user.id).first()

    if membership is None:
        return _json_error('user is not in this room', 403)

    room = db.session.get(Room, room_id)

    if room is None:
        return _json_error('room not found', 404)

    players_count, ready_count = _room_counts(room.id)

    return {
        'status': 'ok',
        'room': _room_payload(room, players_count, ready_count),
        'game_url': url_for('lobby.game_table', room_id=str(room.id)),
    }


@lobby_bp.route('/rooms', methods=['GET'])
def get_rooms():
    public_only = request.args.get('public_only', '1').strip().lower()
    query = Room.query

    if public_only in {'1', 'true', 'yes', 'y'}:
        query = query.filter_by(is_private=False)

    rooms = query.all()

    return {
        'status': 'ok',
        'rooms': [_room_payload(room) for room in rooms]
    }


@lobby_bp.route('/leave', methods=['POST'])
def leave_room():
    if not current_user.is_authenticated:
        return _json_error('authentication required', 401)

    data = _get_request_data()
    room_id_raw = (data.get('room_id') or '').strip()
    result, error, status_code = _leave_current_room(room_id_raw)

    if error is not None:
        return _json_error(error, status_code)

    if data.get('next') == 'index':
        return redirect(url_for('index'))

    return {'status': 'ok', **result}


@lobby_bp.route('/ready', methods=['POST'])
def set_ready():
    if not current_user.is_authenticated:
        return _json_error('authentication required', 401)

    data = _get_request_data()
    room_id_raw = (data.get('room_id') or '').strip()

    query = RoomPlayer.query.filter_by(user_id=current_user.id)

    if room_id_raw:
        try:
            room_uuid = uuid.UUID(room_id_raw)
        except ValueError:
            return _json_error('invalid room_id')

        query = query.filter_by(room_id=room_uuid)

    membership = query.first()

    if membership is None:
        return _json_error('user is not in a room', 404)

    if 'is_ready' in data:
        membership.is_ready = _parse_bool(data.get('is_ready'), default=False)
    else:
        membership.is_ready = not membership.is_ready

    db.session.commit()

    room = db.session.get(Room, membership.room_id)

    return {
        'status': 'ok',
        'is_ready': membership.is_ready,
        'room': _room_payload(room)
    }

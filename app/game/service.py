import uuid
from typing import List, Optional

from app.extensions import db
from app.game.engine import GameRuleError
from app.game.registry import create_game, get_game
from app.models import Room, RoomPlayer, User


class GameServiceError(Exception):
    def __init__(self, message: str, code: str = "service_error", status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def parse_room_id(room_id_raw: Optional[str]) -> uuid.UUID:
    if not room_id_raw:
        raise GameServiceError("room_id required", "missing_room_id")
    try:
        return uuid.UUID(str(room_id_raw))
    except ValueError:
        raise GameServiceError("invalid room_id", "invalid_room_id")


def get_room(room_id: uuid.UUID) -> Room:
    room = db.session.get(Room, room_id)
    if room is None:
        raise GameServiceError("room not found", "room_not_found", 404)
    return room


def get_membership(room_id: uuid.UUID, user_id) -> RoomPlayer:
    membership = RoomPlayer.query.filter_by(room_id=room_id, user_id=user_id).first()
    if membership is None:
        raise GameServiceError("user is not in this room", "not_in_room", 403)
    return membership


def get_player_ids(room_id: uuid.UUID) -> List[str]:
    players = RoomPlayer.query.filter_by(room_id=room_id).order_by(RoomPlayer.seat_index).all()
    if len(players) < 2:
        raise GameServiceError("not enough players to start", "not_enough_players", 409)
    return [str(player.user_id) for player in players]


def get_player_names(player_ids: List[str]) -> dict:
    if not player_ids:
        return {}
    # id — UUID-колонка, нужны UUID-объекты, а не строки.
    uuids = []
    for pid in player_ids:
        try:
            uuids.append(uuid.UUID(str(pid)))
        except (ValueError, AttributeError):
            continue
    if not uuids:
        return {}
    users = User.query.filter(User.id.in_(uuids)).all()
    return {str(user.id): user.display_label for user in users}


def get_game_or_error(room_id: uuid.UUID):
    game = get_game(str(room_id))
    if game is not None:
        return game

    room = get_room(room_id)

    if room.status != "playing":
        raise GameServiceError("game not found", "game_not_found", 404)

    return create_game_for_room(room_id)


def create_game_for_room(room_id: uuid.UUID, starter_id=None):
    room_id = parse_room_id(room_id)
    room = get_room(room_id)

    if starter_id is not None:
        try:
            starter_id = uuid.UUID(str(starter_id))
        except ValueError:
            raise GameServiceError("invalid starter_id", "invalid_starter_id")

    if starter_id is not None and room.owner_id != starter_id:
        raise GameServiceError("only room owner can start the game", "not_room_owner", 403)

    if get_game(str(room_id)) is not None:
        raise GameServiceError("game already exists", "game_exists", 409)

    player_ids = get_player_ids(room_id)
    player_names = get_player_names(player_ids)
    game = create_game(str(room_id), player_ids, player_names=player_names)

    room.status = "playing"
    db.session.commit()

    return game


def finalize_room_if_finished(room_id: uuid.UUID, game):
    if game.engine.state.status != "finished":
        return
    room = db.session.get(Room, room_id)
    if room is None:
        return
    room.status = "finished"

    # Обновляем статистику побед/поражений игроков.
    winner_id = game.engine.state.winner_id
    if winner_id is not None:
        try:
            winner_uuid = uuid.UUID(str(winner_id))
            winner = db.session.get(User, winner_uuid)
            if winner and not winner.is_guest:
                winner.wins = (winner.wins or 0) + 1
        except ValueError:
            pass

    # Всем оставшимся игрокам (кроме победителя) — поражение.
    for pid in game.engine.state.players:
        if str(pid) == str(winner_id):
            continue
        try:
            player_uuid = uuid.UUID(str(pid))
            player = db.session.get(User, player_uuid)
            if player and not player.is_guest:
                player.losses = (player.losses or 0) + 1
        except ValueError:
            pass

    db.session.commit()

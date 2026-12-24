from datetime import datetime, timezone
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.config import LEVELS, REQUIRED_GIFTS_PER_BOARD
from app.models import Board, Gift, User

ACTIVE_BOARD_STATUSES = ("OPEN", "AWAITING_UPGRADE_CHOICE")

# Set to True only if the next Legend must have a confirmed deposit first.
REQUIRE_PAID_FOR_NEXT_LEGEND = False


def next_legend_number(db: Session) -> int:
    return (db.scalar(select(func.max(Board.legend_number))) or 0) + 1


def add_board(db: Session, *, level: int, legend_id: str, status: str = "OPEN") -> Board:
    cfg = LEVELS[level]
    board = Board(
        legend_number=next_legend_number(db),
        level=level,
        gift_amount_kes=int(cfg["gift_amount_kes"]),
        legend_id=legend_id,
        status=status,
    )
    db.add(board)
    db.flush()  # make the number and id visible to the rest of this transaction

    # A Legend's level must never be lower than the board they lead
    legend = db.get(User, legend_id)
    if legend and (legend.current_level or 1) < level:
        legend.current_level = level
    return board


def find_active_board(db: Session, legend_id: str) -> Board | None:
    return db.scalar(
        select(Board)
        .where(Board.legend_id == legend_id, Board.status.in_(ACTIVE_BOARD_STATUSES))
        .order_by(Board.level.desc())
    )


def _level_has_active_board(db: Session, level: int) -> bool:
    """True if any board at this level is still taking deposits or waiting for a Legend's decision."""
    return db.scalar(
        select(Board.id)
        .where(Board.level == level, Board.status.in_(ACTIVE_BOARD_STATUSES))
        .limit(1)
    ) is not None


def _latest_board_led(db: Session, legend_id: str) -> Board | None:
    """The most recent board this member has led, whatever its status."""
    return db.scalar(
        select(Board)
        .where(Board.legend_id == legend_id)
        .order_by(Board.legend_number.desc())
        .limit(1)
    )


def _root_legend_id(db: Session) -> str | None:
    """The first registered member who has led a board. They start the line."""
    return db.scalar(
        select(User.id)
        .join(Board, Board.legend_id == User.id)
        .order_by(User.created_at.asc(), User.id.asc())
        .limit(1)
    )


def _children(db: Session, user_id: str, seen: set[str]) -> list[str]:
    """Active direct invitees of a member, oldest first, skipping anyone already in the line."""
    rows = db.scalars(
        select(User.id)
        .where(User.referred_by_id == user_id, User.status == "ACTIVE")
        .order_by(User.created_at.asc(), User.id.asc())
    ).all()
    return [uid for uid in rows if uid not in seen]


def _invite_line(db: Session) -> list[str]:
    """The order in which members become Legends.

    The first Legend's direct invitees come first, in the order they joined, with no limit.
    After them, the invitees of each of those people follow, in the same order.
    """
    root = _root_legend_id(db)
    if not root:
        return []

    seen = {root}
    line: list[str] = []
    sources: list[str] = []

    for uid in _children(db, root, seen):
        seen.add(uid)
        line.append(uid)
        sources.append(uid)

    i = 0
    while i < len(sources):
        for child in _children(db, sources[i], seen):
            seen.add(child)
            line.append(child)
            sources.append(child)
        i += 1
    return line


def _eligible_next_legend(db: Session, uid: str) -> bool:
    """Active, has not led a board yet, and (if required) has a confirmed deposit."""
    user = db.get(User, uid)
    if not user or user.status != "ACTIVE":
        return False
    if db.scalar(select(Board.id).where(Board.legend_id == uid).limit(1)):
        return False  # already led a board
    if REQUIRE_PAID_FOR_NEXT_LEGEND:
        paid = db.scalar(
            select(Gift.id).where(Gift.sender_id == uid, Gift.status == "CONFIRMED").limit(1)
        )
        if not paid:
            return False
    return True


def _next_in_line(db: Session) -> str | None:
    for uid in _invite_line(db):
        if _eligible_next_legend(db, uid):
            return uid
    return None


def _start_next_legend(db: Session, level: int) -> Board | None:
    """Start the next person in line at a level that has no active board.

    Only runs when a finished board at this level is still waiting for a successor,
    so the new board is linked into the chain that deposits follow.
    """
    if _level_has_active_board(db, level):
        return None

    orphan = db.scalar(
        select(Board)
        .where(
            Board.level == level,
            Board.status == "COMPLETED",
            Board.successor_board_id.is_(None),
        )
        .order_by(Board.completed_at.asc(), Board.legend_number.asc())
        .limit(1)
    )
    if not orphan:
        return None

    candidate = _next_in_line(db)
    if not candidate:
        return None

    new_board = add_board(db, level=level, legend_id=candidate)
    orphan.successor_board_id = new_board.id
    return new_board


def _fill_free_levels(db: Session) -> None:
    db.flush()
    for level in sorted(LEVELS):
        _start_next_legend(db, level)


def run_handover(db: Session) -> None:
    """Start the next person in line at every level that is free and waiting for a successor."""
    _fill_free_levels(db)
    db.commit()


def _current_open_board(db: Session, board: Board) -> Board | None:
    """Follow a board to the board that is taking deposits now.

    An open board is used as it is. A full or completed board hands over to its successor,
    and the search repeats until it reaches an open board.
    """
    seen: set[str] = set()
    current: Board | None = board
    while current is not None and current.id not in seen:
        seen.add(current.id)
        if current.status == "OPEN":
            return current
        if not current.successor_board_id:
            return None
        current = db.get(Board, current.successor_board_id)
    return None


def resolve_funding_board(db: Session, inviter_id: str | None) -> Board | None:
    """Return the open board a person funds when invited by `inviter_id`.

    Any handover that is due is started first. The search then walks up the invite chain
    to the nearest Legend and follows successors to the board taking deposits now.
    """
    run_handover(db)

    seen: set[str] = set()
    current_id = inviter_id
    while current_id and current_id not in seen:
        seen.add(current_id)

        board = find_active_board(db, current_id)
        if board:
            return _current_open_board(db, board)

        last = _latest_board_led(db, current_id)
        if last:
            return _current_open_board(db, last)

        user = db.get(User, current_id)
        if not user:
            return None
        current_id = user.referred_by_id
    return None


def serialize_board(db: Session, board: Board) -> dict:
    legend = db.get(User, board.legend_id)
    confirmed = db.scalars(
        select(Gift)
        .where(Gift.board_id == board.id, Gift.status == "CONFIRMED")
        .order_by(Gift.slot_number.asc())
    ).all()
    return {
        "id": board.id,
        "legend_number": board.legend_number,
        "level": board.level,
        "level_name": LEVELS[board.level]["name"],
        # Always the config price, not the amount stored when the board was created
        "gift_amount_kes": int(LEVELS[board.level]["gift_amount_kes"]),
        "status": board.status,
        "legend_name": legend.full_name if legend else "",
        "legend_phone": legend.phone if legend else "",
        "confirmed_count": len(confirmed),
        "required": REQUIRED_GIFTS_PER_BOARD,
        "slots": [
            {
                "slot_number": g.slot_number,
                "sender_name": g.sender.full_name,
                "sender_phone": g.sender.phone,
                "confirmed_at": g.confirmed_at,
            }
            for g in confirmed
        ],
    }


def confirm_gift(db: Session, *, gift_id: str) -> dict:
    """Confirm a pending deposit and assign the next free slot.

    When the last invitee slot is confirmed, the board is full and waits for the
    current Legend to upgrade or decline. The successor is chosen only after that decision.
    """
    gift = db.get(Gift, gift_id)
    if not gift:
        raise ValueError("Deposit not found")
    if gift.status == "CONFIRMED":
        return {
            "already_processed": True,
            "slot_number": gift.slot_number,
            "board_full": False,
            "successor_board_id": None,
        }
    if gift.status != "PENDING":
        raise ValueError(f"Deposit is {gift.status.lower()} and cannot be confirmed")

    # Lock the board row so two confirmations cannot take the same slot
    board = db.scalar(select(Board).where(Board.id == gift.board_id).with_for_update())
    if not board:
        raise ValueError("Board not found")
    if board.status != "OPEN":
        raise ValueError("Board is not open for deposits")

    confirmed_count = db.scalar(
        select(func.count(Gift.id)).where(Gift.board_id == board.id, Gift.status == "CONFIRMED")
    ) or 0
    next_slot = confirmed_count + 1
    if next_slot > REQUIRED_GIFTS_PER_BOARD:
        raise ValueError(f"Board already has {REQUIRED_GIFTS_PER_BOARD} confirmed deposits")

    gift.status = "CONFIRMED"
    gift.slot_number = next_slot
    gift.confirmed_at = datetime.now(timezone.utc)

    board_full = next_slot == REQUIRED_GIFTS_PER_BOARD
    if board_full:
        board.status = "AWAITING_UPGRADE_CHOICE"

    _fill_free_levels(db)
    db.commit()
    return {
        "already_processed": False,
        "slot_number": next_slot,
        "board_full": board_full,
        "successor_board_id": None,
    }


def resolve_legend_decision(
    db: Session, *, board_id: str, legend_id: str, upgrade: bool
) -> dict:
    board = db.scalar(select(Board).where(Board.id == board_id).with_for_update())
    if not board or board.legend_id != legend_id:
        raise PermissionError("Board not found or not owned by this Legend")
    if board.status != "AWAITING_UPGRADE_CHOICE":
        raise ValueError(f"Board has not reached {REQUIRED_GIFTS_PER_BOARD} confirmed deposits yet")

    legend = db.scalar(select(User).where(User.id == legend_id))
    if not legend:
        raise ValueError("Legend user not found")

    next_level = board.level + 1
    if upgrade and next_level not in LEVELS:
        raise ValueError("No higher level configured")

    board.status = "COMPLETED"
    board.completed_at = datetime.now(timezone.utc)

    upgraded_id = None
    if upgrade:
        upgraded = add_board(db, level=next_level, legend_id=legend.id)
        upgraded_id = upgraded.id
    else:
        legend.status = "REMOVED"

    # The level this board was on is now free: hand it to the next person in line.
    db.flush()
    _fill_free_levels(db)
    db.commit()

    return {
        "outcome": "UPGRADED" if upgrade else "REMOVED",
        "new_level": next_level if upgrade else None,
        "upgraded_board_id": upgraded_id,
        "successor_board_id": board.successor_board_id,
    }


def explain_handover(db: Session) -> dict:
    """Diagnostic: shows the current state of each level and the next person in line."""
    return {
        "levels": {
            level: {
                "active_boards": [
                    {"id": b.id, "status": b.status, "legend_id": b.legend_id}
                    for b in db.scalars(
                        select(Board).where(
                            Board.level == level, Board.status.in_(ACTIVE_BOARD_STATUSES)
                        )
                    ).all()
                ],
                "completed_waiting_for_successor": [
                    b.id
                    for b in db.scalars(
                        select(Board).where(
                            Board.level == level,
                            Board.status == "COMPLETED",
                            Board.successor_board_id.is_(None),
                        )
                    ).all()
                ],
            }
            for level in sorted(LEVELS)
        },
        "invite_line": _invite_line(db),
        "next_in_line": _next_in_line(db),
    }

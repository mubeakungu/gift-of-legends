from datetime import datetime, timezone
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.config import LEVELS, REQUIRED_GIFTS_PER_BOARD
from app.models import Board, Gift, User

ACTIVE_BOARD_STATUSES = ("OPEN", "AWAITING_UPGRADE_CHOICE")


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
    db.flush()  # make the number visible to the next next_legend_number() call
    return board


def find_active_board(db: Session, legend_id: str) -> Board | None:
    return db.scalar(
        select(Board)
        .where(Board.legend_id == legend_id, Board.status.in_(ACTIVE_BOARD_STATUSES))
        .order_by(Board.level.desc())
    )


def _latest_board_led(db: Session, legend_id: str) -> Board | None:
    """The most recent board this member has led, whatever its status."""
    return db.scalar(
        select(Board)
        .where(Board.legend_id == legend_id)
        .order_by(Board.legend_number.desc())
        .limit(1)
    )


def _leads_open_board_at_level(db: Session, user_id: str, level: int) -> bool:
    """True if this member already leads an active board at this level."""
    return db.scalar(
        select(Board.id)
        .where(
            Board.legend_id == user_id,
            Board.level == level,
            Board.status.in_(ACTIVE_BOARD_STATUSES),
        )
        .limit(1)
    ) is not None


def _current_open_board(db: Session, board: Board) -> Board | None:
    """Return the board deposits should go to, starting from `board`.

    An open board is returned as it is. A full or completed board hands over to the board of
    its slot 1 depositor, at the same level. That board may fill too, so the search repeats.
    """
    seen: set[str] = set()
    current: Board | None = board
    while current is not None and current.id not in seen:
        seen.add(current.id)
        if current.status == "OPEN":
            return current

        first_id = db.scalar(
            select(Gift.sender_id).where(
                Gift.board_id == current.id,
                Gift.status == "CONFIRMED",
                Gift.slot_number == 1,
            )
        )
        if not first_id:
            return None

        current = db.scalar(
            select(Board)
            .where(
                Board.legend_id == first_id,
                Board.level == current.level,
                Board.status.in_(ACTIVE_BOARD_STATUSES),
            )
            .order_by(Board.legend_number.asc())
        )
    return None


def resolve_funding_board(db: Session, inviter_id: str | None) -> Board | None:
    """Return the open board a person funds when invited by `inviter_id`.

    The search walks up the invite chain to the nearest Legend. If that Legend's board is full,
    or the Legend declined and was removed, the deposit goes to the board of the next Legend,
    the first depositor on the board.
    """
    seen: set[str] = set()
    current_id = inviter_id
    while current_id and current_id not in seen:
        seen.add(current_id)

        # A Legend with an active board funds it, or the successor if that board is full
        board = find_active_board(db, current_id)
        if board:
            return _current_open_board(db, board)

        # A Legend whose board is completed (declined, removed, or upgraded) hands over to the successor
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
        "gift_amount_kes": board.gift_amount_kes,
        "status": board.status,
        "legend_name": legend.full_name if legend else "",
        "confirmed_count": len(confirmed),
        "required": REQUIRED_GIFTS_PER_BOARD,
        "slots": [
            {
                "slot_number": g.slot_number,
                "sender_name": g.sender.full_name,
                "confirmed_at": g.confirmed_at,
            }
            for g in confirmed
        ],
    }


def _open_successor_board(db: Session, board: Board) -> str | None:
    """When a board fills, the slot 1 depositor becomes Legend of a new board at the same level."""
    first_id = db.scalar(
        select(Gift.sender_id).where(
            Gift.board_id == board.id,
            Gift.status == "CONFIRMED",
            Gift.slot_number == 1,
        )
    )
    if not first_id or _leads_open_board_at_level(db, first_id, board.level):
        return None
    return add_board(db, level=board.level, legend_id=first_id).id


def confirm_gift(db: Session, *, gift_id: str) -> dict:
    """Confirm a pending deposit and assign the next free slot.

    Slot 10: the board is full. The slot 1 depositor becomes Legend of a new board,
    and the current Legend chooses to upgrade or decline.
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
        raise ValueError("Board already has 10 confirmed gifts")

    gift.status = "CONFIRMED"
    gift.slot_number = next_slot
    gift.confirmed_at = datetime.now(timezone.utc)

    board_full = next_slot == REQUIRED_GIFTS_PER_BOARD
    successor_board_id = None
    if board_full:
        board.status = "AWAITING_UPGRADE_CHOICE"
        successor_board_id = _open_successor_board(db, board)

    db.commit()
    return {
        "already_processed": False,
        "slot_number": next_slot,
        "board_full": board_full,
        "successor_board_id": successor_board_id,
    }


def resolve_legend_decision(
    db: Session, *, board_id: str, legend_id: str, upgrade: bool
) -> dict:
    board = db.scalar(select(Board).where(Board.id == board_id).with_for_update())
    if not board or board.legend_id != legend_id:
        raise PermissionError("Board not found or not owned by this Legend")
    if board.status != "AWAITING_UPGRADE_CHOICE":
        raise ValueError("Board has not reached 10 confirmed gifts yet")

    legend = db.scalar(select(User).where(User.id == legend_id))
    if not legend:
        raise ValueError("Legend user not found")

    next_level = board.level + 1
    if upgrade and next_level not in LEVELS:
        raise ValueError("No higher level configured")

    board.status = "COMPLETED"
    board.completed_at = datetime.now(timezone.utc)

    if upgrade:
        legend.current_level = next_level
        upgraded = add_board(db, level=next_level, legend_id=legend.id)
        db.commit()
        return {
            "outcome": "UPGRADED",
            "new_level": next_level,
            "upgraded_board_id": upgraded.id,
        }

    # Declined upgrade -> Legend is removed from the platform
    legend.status = "REMOVED"
    db.commit()
    return {"outcome": "REMOVED"}

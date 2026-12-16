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


def resolve_funding_board(db: Session, inviter_id: str | None) -> Board | None:
    """Return the board a person funds when invited by `inviter_id`.

    If the inviter is a Legend with an active board, that board is used. Otherwise the
    search walks up the invite chain until it finds an ancestor Legend with an active board.
    """
    seen: set[str] = set()
    current_id = inviter_id
    while current_id and current_id not in seen:
        seen.add(current_id)
        board = find_active_board(db, current_id)
        if board:
            return board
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


def confirm_gift(db: Session, *, gift_id: str) -> dict:
    """Confirm a pending deposit and assign the next free slot.

    Slot 1: the depositor becomes Legend of a new board at the same level, and gets their invite link.
    Slot 10: the board is full and waits for the Legend's upgrade or decline decision.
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
    if board_full:
        board.status = "AWAITING_UPGRADE_CHOICE"

    successor_board_id = None
    if next_slot == 1 and not _leads_open_board_at_level(db, gift.sender_id, board.level):
        # The first gifter becomes Legend now, with their own board and invite link
        successor_board_id = add_board(db, level=board.level, legend_id=gift.sender_id).id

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

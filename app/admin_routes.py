import secrets
from collections import defaultdict

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.board_engine import (
    ACTIVE_BOARD_STATUSES,
    _invite_line,
    _next_in_line,
    _root_legend_id,
    serialize_board,
)
from app.config import ADMIN_KEY, LEVELS
from app.database import get_db
from app.models import Board, Gift, User


def require_admin(x_admin_key: str | None = Header(default=None)) -> None:
    if not ADMIN_KEY:
        raise HTTPException(status_code=503, detail="Admin access is not configured")
    if not x_admin_key or not secrets.compare_digest(x_admin_key, ADMIN_KEY):
        raise HTTPException(status_code=401, detail="Invalid admin key")


router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


def _name(db: Session, user_id: str | None) -> str | None:
    user = db.get(User, user_id) if user_id else None
    return user.full_name if user else None


def _board_row(db: Session, board: Board) -> dict:
    row = serialize_board(db, board)
    legend = db.get(User, board.legend_id)
    successor = db.get(Board, board.successor_board_id) if board.successor_board_id else None
    row.update({
        "legend_phone": legend.phone if legend else None,
        "successor_legend_number": successor.legend_number if successor else None,
        "completed_at": board.completed_at,
    })
    return row


@router.get("/overview")
def overview(db: Session = Depends(get_db)):
    users = dict(db.execute(select(User.status, func.count(User.id)).group_by(User.status)).all())

    gift_rows = db.execute(
        select(Gift.status, func.count(Gift.id), func.coalesce(func.sum(Gift.amount_kes), 0))
        .group_by(Gift.status)
    ).all()
    deposits = {s: {"count": c, "kes": int(total)} for s, c, total in gift_rows}

    board_rows = db.execute(
        select(Board.level, Board.status, func.count(Board.id)).group_by(Board.level, Board.status)
    ).all()
    counts = defaultdict(lambda: defaultdict(int))
    for level, status, n in board_rows:
        counts[level][status] = n

    levels = [
        {
            "level": lvl,
            "name": LEVELS[lvl]["name"],
            "OPEN": counts[lvl]["OPEN"],
            "AWAITING_UPGRADE_CHOICE": counts[lvl]["AWAITING_UPGRADE_CHOICE"],
            "COMPLETED": counts[lvl]["COMPLETED"],
        }
        for lvl in sorted(LEVELS)
    ]

    nxt = _next_in_line(db)
    return {
        "users": users,
        "deposits": deposits,
        "levels": levels,
        "line_length": len(_invite_line(db)),
        "next_in_line_id": nxt,
        "next_in_line_name": _name(db, nxt),
    }


@router.get("/flow")
def flow(db: Session = Depends(get_db)):
    root = _root_legend_id(db)
    nxt = _next_in_line(db)

    line = []
    for pos, uid in enumerate(_invite_line(db), start=1):
        u = db.get(User, uid)
        led = db.scalar(select(func.count(Board.id)).where(Board.legend_id == uid)) or 0
        paid = db.scalar(
            select(func.count(Gift.id)).where(Gift.sender_id == uid, Gift.status == "CONFIRMED")
        ) or 0
        line.append({
            "position": pos,
            "id": uid,
            "full_name": u.full_name,
            "status": u.status,
            "boards_led": led,
            "paid_deposits": paid,
            "is_next": uid == nxt,
        })

    active = []
    for lvl in sorted(LEVELS):
        boards = db.scalars(
            select(Board).where(Board.level == lvl, Board.status.in_(ACTIVE_BOARD_STATUSES))
        ).all()
        active.extend(_board_row(db, b) for b in boards)

    return {
        "root": {"id": root, "full_name": _name(db, root)},
        "next_in_line_id": nxt,
        "line": line,
        "active_boards": active,
    }


@router.get("/legends")
def legends(db: Session = Depends(get_db)):
    led_ids = select(Board.legend_id).distinct()
    users = db.scalars(
        select(User).where(User.id.in_(led_ids)).order_by(User.created_at.asc())
    ).all()

    out = []
    for u in users:
        boards = db.scalars(
            select(Board).where(Board.legend_id == u.id).order_by(Board.legend_number.asc())
        ).all()
        out.append({
            "id": u.id,
            "full_name": u.full_name,
            "phone": u.phone,
            "status": u.status,
            "current_level": u.current_level,
            "invited_by": _name(db, u.referred_by_id),
            "boards": [_board_row(db, b) for b in boards],
        })
    return {"legends": out}


@router.get("/boards")
def boards(
    level: int | None = None,
    status: str | None = None,
    db: Session = Depends(get_db),
):
    stmt = select(Board).order_by(Board.level.asc(), Board.legend_number.asc())
    if level is not None:
        stmt = stmt.where(Board.level == level)
    if status:
        stmt = stmt.where(Board.status == status)
    return {"boards": [_board_row(db, b) for b in db.scalars(stmt).all()]}


@router.get("/deposits")
def deposits(
    status: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
    db: Session = Depends(get_db),
):
    stmt = select(Gift).order_by(Gift.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(Gift.status == status)
    rows = db.scalars(stmt).all()
    return {
        "deposits": [
            {
                "id": g.id,
                "sender_name": g.sender.full_name,
                "sender_phone": g.sender.phone,
                "invited_by": _name(db, g.sender.referred_by_id),
                "legend_number": g.board.legend_number if g.board else None,
                "level": g.board.level if g.board else None,
                "amount_kes": g.amount_kes,
                "status": g.status,
                "slot_number": g.slot_number,
                "created_at": g.created_at,
                "confirmed_at": g.confirmed_at,
            }
            for g in rows
        ]
    }


@router.get("/users")
def users(q: str | None = None, db: Session = Depends(get_db)):
    stmt = select(User).order_by(User.created_at.desc()).limit(300)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.full_name.ilike(like), User.phone.ilike(like)))
    return {
        "users": [
            {
                "id": u.id,
                "full_name": u.full_name,
                "phone": u.phone,
                "status": u.status,
                "current_level": u.current_level,
                "invited_by": _name(db, u.referred_by_id),
                "joined_at": u.created_at,
            }
            for u in db.scalars(stmt).all()
        ]
    }

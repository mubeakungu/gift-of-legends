import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.auth import create_access_token, get_current_user_id, hash_password, verify_password
from app.board_engine import (
    add_board,
    find_active_board,
    resolve_funding_board,
    resolve_legend_decision,
    serialize_board,
    confirm_gift,
)
from app.config import ADMIN_KEY, LEVELS
from app.phone import normalize_kenyan_phone
from app.database import get_db
from app.models import Board, Gift, User
from app.schemas import DecisionRequest, LoginRequest, RegisterRequest

router = APIRouter(prefix="/api")

# How long a generated invite link works. A Legend can generate a new one at any time.
INVITE_LINK_MINUTES = 15


def _user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "full_name": user.full_name,
        "phone": user.phone,
        "referral_code": user.referral_code,
        "current_level": user.current_level,
        "status": user.status,
    }


def _auth_response(user: User) -> dict:
    return {"token": create_access_token(user.id), "user": _user_payload(user)}


def _leads_a_board(db: Session, user_id: str) -> bool:
    """True while a member leads a board. Only Legends can have an invite link."""
    return db.scalar(select(Board.id).where(Board.legend_id == user_id).limit(1)) is not None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _invite_is_valid(user: User) -> bool:
    """True if the member's current invite link has not expired yet."""
    if not user.referral_code or user.invite_expires_at is None:
        return False
    expires = user.invite_expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return _now() < expires


def _new_referral_code(db: Session) -> str:
    for _ in range(10):
        code = secrets.token_hex(4).upper()
        if not db.scalar(select(User.id).where(User.referral_code == code)):
            return code
    raise HTTPException(status_code=500, detail="Could not generate an invite code, try again")


def _issue_invite(db: Session, user: User) -> None:
    """Replace the member's invite link. The old code stops working straight away."""
    user.referral_code = _new_referral_code(db)
    user.invite_expires_at = _now() + timedelta(minutes=INVITE_LINK_MINUTES)


def _active_user_by_code(db: Session, code: str) -> User | None:
    """An invite code only works if its owner is an active Legend and the link has not expired."""
    user = db.scalar(
        select(User).where(User.referral_code == code.strip().upper(), User.status == "ACTIVE")
    )
    if user and _leads_a_board(db, user.id) and _invite_is_valid(user):
        return user
    return None


@router.post("/auth/register", status_code=201)
def register(req: RegisterRequest, db: Session = Depends(get_db)):
    try:
        phone = normalize_kenyan_phone(req.phone)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if db.scalar(select(User).where(User.phone == phone)):
        raise HTTPException(status_code=409, detail="Phone number already registered")

    existing_users = db.scalar(select(func.count(User.id))) or 0
    is_first_user = existing_users == 0
    code = (req.referral_code or "").strip()

    # Only the first user can join without an invite. Everyone after needs a valid invite link.
    if not is_first_user and not code:
        raise HTTPException(
            status_code=400,
            detail="An invite link is required to join Gift of Legends. Ask a member for their link.",
        )

    inviter = None
    if code:
        inviter = _active_user_by_code(db, code)
        if not inviter:
            raise HTTPException(
                status_code=400,
                detail="This invite link is no longer valid. Ask your inviter for a new one.",
            )

    user = User(
        full_name=req.full_name.strip(),
        phone=phone,
        password_hash=hash_password(req.password),
        referral_code=_new_referral_code(db),
        referred_by_id=inviter.id if inviter else None,
    )
    db.add(user)
    db.flush()

    # The very first user becomes the initial Level 1 Legend
    if is_first_user:
        add_board(db, level=1, legend_id=user.id)

    db.commit()
    return _auth_response(user)


@router.post("/auth/login")
def login(req: LoginRequest, db: Session = Depends(get_db)):
    try:
        phone = normalize_kenyan_phone(req.phone)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    user = db.scalar(select(User).where(User.phone == phone))
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid phone number or password")
    if user.status == "REMOVED":
        raise HTTPException(
            status_code=403,
            detail="This account is no longer active on Gift of Legends. Contact support if you think this is a mistake.",
        )
    return _auth_response(user)


@router.get("/referrals/{referral_code}")
def get_referrer(referral_code: str, db: Session = Depends(get_db)):
    """Public lookup used by the registration page to show who invited the visitor."""
    inviter = _active_user_by_code(db, referral_code)
    if not inviter:
        raise HTTPException(status_code=404, detail="Invite link not found or expired")
    return {"inviter_name": inviter.full_name}


@router.get("/boards/invite/{referral_code}")
def get_board_by_invite(referral_code: str, db: Session = Depends(get_db)):
    inviter = _active_user_by_code(db, referral_code)
    if not inviter:
        raise HTTPException(status_code=404, detail="Invite link not found or expired")

    board = resolve_funding_board(db, inviter.id)
    if not board:
        raise HTTPException(status_code=404, detail="No active board is open for this invite")

    return {
        "inviter": {"full_name": inviter.full_name},
        "board": serialize_board(db, board),
        # The Legend's M-Pesa number, shown on the deposit page
        "legend_phone": board.legend.phone,
    }


@router.post("/me/invite-link")
def generate_invite_link(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    """Generate a new invite link. Only Legends can do this. The previous link stops working."""
    user = db.get(User, user_id)
    if not user or user.status != "ACTIVE":
        raise HTTPException(status_code=403, detail="Active account required")
    if not _leads_a_board(db, user.id):
        raise HTTPException(status_code=403, detail="Your invite link unlocks when you become a Legend")

    _issue_invite(db, user)
    db.commit()
    return {
        "referral_code": user.referral_code,
        "expires_at": user.invite_expires_at.isoformat(),
        "minutes": INVITE_LINK_MINUTES,
    }


@router.get("/boards/overview")
def boards_overview(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    """All boards across every level, with their deposits, for the dashboard."""
    boards = db.scalars(
        select(Board).order_by(Board.level.asc(), Board.legend_number.asc())
    ).all()
    return {"boards": [serialize_board(db, b) for b in boards]}


@router.get("/levels")
def list_levels():
    """Gift levels from config.py, shown on the dashboard."""
    return {"levels": [LEVELS[k] for k in sorted(LEVELS)]}


@router.get("/me")
def me(user_id: str = Depends(get_current_user_id), db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    unlocked = _leads_a_board(db, user.id)
    valid = unlocked and _invite_is_valid(user)

    user_data = _user_payload(user)
    # The code is only sent while the link is valid
    if not valid:
        user_data["referral_code"] = None
    user_data["invite_unlocked"] = unlocked
    user_data["invite_valid"] = valid
    user_data["invite_expires_at"] = user.invite_expires_at.isoformat() if valid else None

    inviter = db.get(User, user.referred_by_id) if user.referred_by_id else None
    funding = resolve_funding_board(db, user.referred_by_id)

    deposit = None
    if funding:
        last = db.scalar(
            select(Gift)
            .where(Gift.board_id == funding.id, Gift.sender_id == user.id)
            .order_by(Gift.created_at.desc())
        )
        if last:
            deposit = {"id": last.id, "status": last.status, "slot_number": last.slot_number}

    my_board = find_active_board(db, user.id)

    invitees = db.scalars(
        select(User).where(User.referred_by_id == user.id).order_by(User.created_at.desc())
    ).all()
    invitee_rows = []
    for invitee in invitees:
        paid = db.scalar(
            select(func.count(Gift.id)).where(
                Gift.sender_id == invitee.id, Gift.status == "CONFIRMED"
            )
        ) or 0
        invitee_rows.append(
            {
                "full_name": invitee.full_name,
                "joined_at": invitee.created_at,
                "has_deposited": paid > 0,
            }
        )

    return {
        "user": user_data,
        "invited_by": {"full_name": inviter.full_name} if inviter else None,
        "funding_board": serialize_board(db, funding) if funding else None,
        # The Legend's M-Pesa number for the board this user funds
        "funding_legend_phone": funding.legend.phone if funding else None,
        "deposit": deposit,
        "my_board": serialize_board(db, my_board) if my_board else None,
        "invitees": invitee_rows,
    }


@router.post("/boards/{board_id}/gift", status_code=201)
def record_deposit(
    board_id: str,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    """Record a deposit as PENDING. The board's Legend confirms it once the money has arrived."""
    sender = db.get(User, user_id)
    if not sender or sender.status != "ACTIVE":
        raise HTTPException(status_code=403, detail="Active account required")

    board = db.get(Board, board_id)
    if not board:
        raise HTTPException(status_code=404, detail="Board not found")

    funding = resolve_funding_board(db, sender.referred_by_id)
    if not funding or funding.id != board.id:
        raise HTTPException(status_code=400, detail="This board is not linked to your invitation")
    if board.status != "OPEN":
        raise HTTPException(status_code=400, detail="Board is not open for deposits")
    if board.legend_id == sender.id:
        raise HTTPException(status_code=400, detail="Legend cannot deposit to their own board")

    existing = db.scalar(
        select(Gift.id).where(
            Gift.board_id == board.id,
            Gift.sender_id == sender.id,
            Gift.status.in_(["PENDING", "CONFIRMED"]),
        )
    )
    if existing:
        raise HTTPException(status_code=409, detail="You already have a deposit for this Legend")

    gift = Gift(
        board_id=board.id,
        sender_id=sender.id,
        legend_id=board.legend_id,
        amount_kes=board.gift_amount_kes,
        status="PENDING",
    )
    db.add(gift)
    db.commit()

    return {
        "message": "Deposit recorded and waiting for confirmation.",
        "gift_id": gift.id,
        "legend_number": board.legend_number,
        "amount_kes": board.gift_amount_kes,
        "status": gift.status,
    }


@router.get("/gifts/{gift_id}")
def gift_status(
    gift_id: str,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    gift = db.get(Gift, gift_id)
    if not gift or gift.sender_id != user_id:
        raise HTTPException(status_code=404, detail="Deposit not found")
    return {
        "id": gift.id,
        "status": gift.status,
        "slot_number": gift.slot_number,
        "amount_kes": gift.amount_kes,
    }


@router.get("/legend/pending-deposits")
def legend_pending_deposits(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    """Deposits waiting for confirmation on boards this user leads."""
    gifts = db.scalars(
        select(Gift)
        .join(Board, Gift.board_id == Board.id)
        .where(Board.legend_id == user_id, Gift.status == "PENDING")
        .order_by(Gift.created_at.asc())
    ).all()
    return [
        {
            "id": g.id,
            "sender_name": g.sender.full_name,
            "sender_phone": g.sender.phone,
            "legend_number": g.board.legend_number,
            "amount_kes": g.amount_kes,
            "created_at": g.created_at,
        }
        for g in gifts
    ]


@router.post("/legend/pending-deposits/{gift_id}/confirm")
def legend_confirm_deposit(
    gift_id: str,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    """Only the Legend who leads the board can confirm a deposit to it."""
    gift = db.get(Gift, gift_id)
    if not gift:
        raise HTTPException(status_code=404, detail="Deposit not found")
    if gift.board.legend_id != user_id:
        raise HTTPException(status_code=403, detail="Only this board's Legend can confirm deposits")
    try:
        return confirm_gift(db, gift_id=gift_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _require_admin(x_admin_key: str | None) -> None:
    if not ADMIN_KEY:
        raise HTTPException(status_code=503, detail="Admin access is not configured")
    if not x_admin_key or not secrets.compare_digest(x_admin_key, ADMIN_KEY):
        raise HTTPException(status_code=401, detail="Invalid admin key")


@router.get("/admin/gifts")
def list_pending_deposits(
    x_admin_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    _require_admin(x_admin_key)
    gifts = db.scalars(
        select(Gift).where(Gift.status == "PENDING").order_by(Gift.created_at.asc())
    ).all()
    return [
        {
            "id": g.id,
            "sender_name": g.sender.full_name,
            "sender_phone": g.sender.phone,
            "legend_number": g.board.legend_number,
            "amount_kes": g.amount_kes,
            "created_at": g.created_at,
        }
        for g in gifts
    ]


@router.post("/admin/gifts/{gift_id}/confirm")
def admin_confirm_deposit(
    gift_id: str,
    x_admin_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    _require_admin(x_admin_key)
    try:
        return confirm_gift(db, gift_id=gift_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/boards/{board_id}/decision")
def legend_decision(
    board_id: str,
    req: DecisionRequest,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    try:
        return resolve_legend_decision(
            db, board_id=board_id, legend_id=user_id, upgrade=req.upgrade
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

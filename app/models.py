import uuid
from datetime import datetime
from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database import Base


def new_id() -> str:
    return str(uuid.uuid4())


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    referral_code: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)
    # The inviter this person signed up through. Deposits are attributed to this chain.
    referred_by_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("users.id"), nullable=True, index=True
    )
    # When the current invite link stops working. Set when a member generates a link.
    invite_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("ACTIVE", "REMOVED", name="user_status"), default="ACTIVE", nullable=False
    )
    current_level: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    boards_as_legend: Mapped[list["Board"]] = relationship(
        back_populates="legend", foreign_keys="Board.legend_id"
    )


class Board(Base):
    __tablename__ = "boards"
    __table_args__ = (
        Index("ix_boards_level_status", "level", "status"),
        Index("ix_boards_legend_status", "legend_id", "status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    # Sequential number shown to depositors as "Legend #N"
    legend_number: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    gift_amount_kes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("OPEN", "AWAITING_UPGRADE_CHOICE", "COMPLETED", name="board_status"),
        default="OPEN",
        nullable=False,
    )
    legend_id: Mapped[str] = mapped_column(String, ForeignKey("users.id"), nullable=False)
    # The board that takes over deposits once this one is full. Set when it fills.
    successor_board_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    legend: Mapped["User"] = relationship(back_populates="boards_as_legend", foreign_keys=[legend_id])
    gifts: Mapped[list["Gift"]] = relationship(back_populates="board")


class Gift(Base):
    __tablename__ = "gifts"
    __table_args__ = (
        UniqueConstraint("board_id", "slot_number", name="uq_gift_board_slot"),
        Index("ix_gifts_board_status_slot", "board_id", "status", "slot_number"),
        Index("ix_gifts_board_sender", "board_id", "sender_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    board_id: Mapped[str] = mapped_column(String, ForeignKey("boards.id"), nullable=False)
    sender_id: Mapped[str] = mapped_column(String, ForeignKey("users.id"), nullable=False)
    legend_id: Mapped[str] = mapped_column(String, ForeignKey("users.id"), nullable=False)
    slot_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount_kes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("PENDING", "CONFIRMED", "FAILED", name="gift_status"),
        default="PENDING",
        nullable=False,
    )
    checkout_request_id: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    mpesa_receipt: Mapped[str | None] = mapped_column(String(60), unique=True, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    board: Mapped["Board"] = relationship(back_populates="gifts")
    sender: Mapped["User"] = relationship(foreign_keys=[sender_id])

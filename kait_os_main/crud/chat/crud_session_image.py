from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from kait_os_main.db_models.session_image import SessionImage


async def add_image(
    db: AsyncSession, session_id: UUID, user_id: UUID | None, filename: str | None, mime: str | None, image_base64: str
) -> SessionImage:
    image = SessionImage(
        session_id=session_id, user_id=user_id, filename=filename, mime=mime, image_base64=image_base64
    )
    db.add(image)
    await db.flush()
    await db.refresh(image)  # Get updated fields (id, timestamps, etc.)
    # Note: Caller (router/service) is responsible for commit/rollback
    return image


async def list_images(db: AsyncSession, session_id: UUID) -> list[SessionImage]:
    result = await db.execute(select(SessionImage).where(SessionImage.session_id == session_id))
    return result.scalars().all()


async def delete_image(db: AsyncSession, image_id: UUID) -> bool:
    obj = await db.get(SessionImage, image_id)
    if not obj:
        return False
    await db.delete(obj)
    await db.flush()
    # Note: Caller (router/service) is responsible for commit/rollback
    return True

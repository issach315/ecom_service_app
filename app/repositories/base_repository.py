"""
A generic base repository providing CRUD building blocks any model-specific
repository can inherit and extend.

Why this file exists
---------------------
Every repository in this app (today just `ProductRepository`, potentially
`OrderRepository`/`CategoryRepository` later) needs the same handful of raw
operations: add an object to the session, flush pending changes, delete an
object. Writing that boilerplate fresh in every repository violates DRY and
risks subtle inconsistencies (one repository forgets to flush after add,
another does). `BaseRepository[ModelType]` centralizes it once, generically,
using Python's `Generic` typing so `BaseRepository[Product]` gives you fully
type-checked methods (`get_by_id` returns `Product | None`, not `Any`).

This class deliberately does NOT include filtering/searching/pagination —
those are Product-specific concerns (only Product has `deleted_at`,
`category`, `brand`, etc.) and belong in `ProductRepository`, not here.
"""

from typing import Generic, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import Base

# `bound=Base` restricts this TypeVar to only ever be a SQLAlchemy model
# class (something that inherits our declarative Base) — `BaseRepository[str]`
# would be a type error, catching a whole class of "used this repository
# with the wrong kind of thing" mistakes at type-check time rather than at
# runtime.
ModelType = TypeVar("ModelType", bound=Base)


class BaseRepository(Generic[ModelType]):
    """
    Generic repository base class.

    Subclasses call `super().__init__(session, ModelClass)` and then add
    their own domain-specific query methods (see ProductRepository). The
    `session` is injected (see api/dependencies.py) rather than created
    here — repositories never open their own database connections; they're
    handed a session that's already scoped to the current request by
    `core/database.py`'s `get_db` dependency. This is Dependency Injection
    applied to the persistence layer: a repository is easy to unit test by
    passing in a fake/mock session, because it never reaches out and grabs
    a real one itself.
    """

    def __init__(self, session: AsyncSession, model: type[ModelType]) -> None:
        self.session = session
        self.model = model

    async def get_by_id(self, entity_id: int) -> ModelType | None:
        """
        Fetch a single row by primary key.

        `AsyncSession.get()` is SQLAlchemy's dedicated primary-key lookup
        API — it's preferred over `select(Model).where(Model.id == x)` for
        plain PK lookups because it can first check the session's identity
        map (an in-memory cache of already-loaded objects within this same
        request) before hitting the database at all. Note: ProductRepository
        overrides this with its own `get_by_id` that also excludes
        soft-deleted rows — plain PK lookup alone doesn't know about that
        business rule, which is specific to Product, not generic to every model.
        """
        return await self.session.get(self.model, entity_id)

    async def add(self, instance: ModelType) -> ModelType:
        """
        Stage a new instance for insertion and flush it immediately.

        `session.add()` only marks the instance as "pending" in SQLAlchemy's
        Unit of Work — no SQL has been sent yet. `flush()` is what actually
        sends the `INSERT` statement to MySQL, within the current
        transaction. We flush (not commit) here so the caller gets back an
        instance with its database-assigned `id` populated, while leaving
        the decision of when to permanently commit up to the service layer
        — see this file's module-level note on transaction boundaries.
        """
        self.session.add(instance)
        await self.session.flush()
        return instance

    async def delete(self, instance: ModelType) -> None:
        """
        Hard-delete a row. Not used for Product (which uses soft delete —
        see ProductRepository.soft_delete), but kept here as a genuinely
        generic capability for any future model that doesn't need an audit
        trail of deletion.
        """
        await self.session.delete(instance)
        await self.session.flush()

    async def commit(self) -> None:
        """
        Permanently persist all changes made in this session's transaction
        so far, making them visible to other database connections.

        Exposed on the repository (rather than making the service reach
        into `session.commit()` directly) so the service layer's code reads
        as "repository operations", keeping SQLAlchemy's `AsyncSession` API
        from leaking directly into service.py — the service still shouldn't
        need to import anything from `sqlalchemy` itself.
        """
        await self.session.commit()

    async def refresh(self, instance: ModelType) -> None:
        """
        Reload `instance`'s attributes from the database — used after a
        commit when we need to see server-generated/updated values (e.g.
        `updated_at` after MySQL's `ON UPDATE CURRENT_TIMESTAMP` fires).
        """
        await self.session.refresh(instance)

"""Imports every model module, so all tables are registered on `Base.metadata`.

Migrations and tests import `Base` from this file, not from `app.core.db`.
Add each new module's models here.
"""

from app.core.db import Base
from app.modules.identity import models as identity_models
from app.modules.tenancy import models as tenancy_models

__all__ = ["Base", "identity_models", "tenancy_models"]

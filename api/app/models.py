"""Imports every model module, so all tables are registered on `Base.metadata`.

Migrations and tests import `Base` from this file, not from `app.core.db`.
Add each new module's models here.
"""

from app.core.db import Base
from app.modules.addresses import models as address_models
from app.modules.catalogue import models as catalogue_models
from app.modules.diagnostics import models as diagnostics_models
from app.modules.identity import models as identity_models
from app.modules.notifications import models as notification_models
from app.modules.orders import models as order_models
from app.modules.payments import models as payment_models
from app.modules.sync import models as sync_models
from app.modules.tenancy import models as tenancy_models

__all__ = [
    "Base",
    "address_models",
    "catalogue_models",
    "diagnostics_models",
    "identity_models",
    "notification_models",
    "order_models",
    "payment_models",
    "sync_models",
    "tenancy_models",
]

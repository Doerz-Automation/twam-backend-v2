import strawberry
from strawberry.types import Info
from django.contrib.auth import authenticate, login, logout
from django.utils.crypto import get_random_string
from django.core.mail import send_mail
from django.utils.timezone import now, timedelta
from django.http import HttpRequest
from api.expiry import expire_due_if_needed
from api.middlewares import DebugJWTMiddleware
from strawberry.extensions import Extension
from api.mutation import Mutation
from api.query import Query
import logging

logger = logging.getLogger(__name__)

class ExpireDueRowsExtension(Extension):
    """Ends channels/ads that are past their end date before a request is served,
    so what the app and admin panel read is current even if the scheduler is off
    or behind. Throttled to one run a minute per process; see api/expiry.py."""

    def on_request_start(self):
        expire_due_if_needed()


schema = strawberry.Schema(
    query=Query,
    mutation=Mutation,
    # Middleware is added as an extension
    extensions=[DebugJWTMiddleware, ExpireDueRowsExtension],
)


def get_context(request: HttpRequest):
    return {"request": request}

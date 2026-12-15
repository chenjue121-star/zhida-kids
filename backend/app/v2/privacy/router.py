from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.v2.core.database import get_db
from app.v2.identity.tokens import current_user
from app.v2.privacy import service
from app.v2.privacy.policy import policy
from app.v2.privacy.schemas import ConsentInput, RequestInput

router = APIRouter()


@router.get('/privacy/policy')
def current_policy(request: Request):
    return policy(request.app.state.settings)


@router.get('/privacy/status')
def status(request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    return service.consent_status(db, user, request.app.state.settings)


@router.post('/privacy/consents')
def accept(body: ConsentInput, request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    return service.record_consent(db, user, request.app.state.settings, body, request.app.state.clock())


@router.post('/privacy/consents/revoke')
def revoke(request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    return service.revoke_consent(db, user, request.app.state.settings, request.app.state.clock())


@router.get('/privacy/requests')
def requests(user=Depends(current_user), db: Session = Depends(get_db)):
    return service.list_requests(db, user)


@router.post('/privacy/requests', status_code=201)
def submit(body: RequestInput, request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    return service.submit_request(db, user, body, request.app.state.clock())

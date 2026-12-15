"""A1: consent withdrawal must take effect across weather and model calls."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import func, select

from app.v2.identity.models import User
from app.v2.outfits.models import OutfitPlan, Recommendation, RecommendationRequest, Reservation
from app.v2.privacy.admin import close_account_access
from app.v2.weather.forecast import unknown
from test_c_outfits import inputs, plan_body, recommendation, save, wardrobe
from test_c_transactions import sharing_setup
from test_launch_actor_fences import enforce


def withdraw_during_forecast(client, headers):
    responses = []

    def forecast(payload):
        responses.append(client.post('/v2/privacy/consents/revoke', headers=headers))
        return unknown(payload['target_date'], payload)

    client.app.state.forecast_provider = forecast
    return responses


def assert_withdrawn(responses, result):
    assert len(responses) == 1
    assert responses[0].status_code == 200 and not responses[0].json()['accepted']
    assert result.status_code == 403
    assert result.json()['error']['code'] == 'PRIVACY_CONSENT_REQUIRED'


@pytest.mark.parametrize('actor', [0, 1, 2])
def test_context_stops_after_withdrawal_and_resumes_after_consent(client, wardrobe, auth, actor):
    root, users, _, kid, garments = wardrobe
    headers = auth(users[actor])
    enforce(client, users[actor], auth)
    revoked = withdraw_during_forecast(client, headers)
    result = client.get(root + '/outfits/context', params=inputs(kid), headers=headers)
    assert_withdrawn(revoked, result)

    client.app.state.forecast_provider = None
    enforce(client, users[actor], auth)
    resumed = client.get(root + '/outfits/context', params=inputs(kid), headers=headers)
    assert resumed.status_code == 200
    assert len(resumed.json()['garments']) == len(garments)


@pytest.mark.parametrize('replay', [False, True])
def test_recommend_refuses_new_or_cached_results_after_withdrawal(client, wardrobe, auth, replay):
    root, users, headers, kid, _ = wardrobe
    enforce(client, users[0], auth)
    if replay:
        _, payload = recommendation(client, root, headers, kid)
    else:
        payload = inputs(kid, draft_id='draft', request_id='request')
    provider = Mock()
    client.app.state.outfit_provider = provider
    revoked = withdraw_during_forecast(client, headers)
    result = client.post(root + '/outfits/recommend', json=payload, headers=headers)
    assert_withdrawn(revoked, result)
    provider.recommend.assert_not_called()
    with client.app.state.session_factory() as db:
        for model in (Recommendation, RecommendationRequest):
            assert db.scalar(select(func.count()).select_from(model)) == int(replay)


@pytest.mark.parametrize('timeout', [False, True])
def test_withdrawal_during_model_call_prevents_result_or_fallback_publication(client, wardrobe, auth, timeout):
    root, users, headers, kid, _ = wardrobe
    enforce(client, users[0], auth)
    revoked = []

    def recommend(payload):
        revoked.append(client.post('/v2/privacy/consents/revoke', headers=headers))
        if timeout:
            raise TimeoutError
        return {'garment_ids': [item['garment_id'] for item in payload['combinations'][0]]}

    client.app.state.outfit_provider = SimpleNamespace(recommend=recommend)
    payload = inputs(kid, draft_id='draft', request_id='request')
    result = client.post(root + '/outfits/recommend', json=payload, headers=headers)
    assert_withdrawn(revoked, result)
    with client.app.state.session_factory() as db:
        assert db.scalar(select(Recommendation)) is None
        # The pre-call idempotency record must not carry any private result.
        assert db.scalars(select(RecommendationRequest)).one().response is None

    enforce(client, users[0], auth)
    client.app.state.outfit_provider = None
    retry = client.post(root + '/outfits/recommend', json=payload, headers=headers)
    assert retry.status_code == 409 and retry.json()['error']['code'] == 'RECOMMENDATION_PENDING'
    fresh, _ = recommendation(client, root, headers, kid)
    assert fresh['items'] and not fresh['cached']


def test_closed_actor_is_rejected_before_family_lookup_after_forecast(client, wardrobe, auth):
    root, users, _, kid, _ = wardrobe
    editor = users[1]
    enforce(client, editor, auth)

    def forecast(payload):
        with client.app.state.session_factory.begin() as other:
            close_account_access(other, other.get(User, int(editor['user']['id'])), client.app.state.clock())
        return unknown(payload['target_date'], payload)

    client.app.state.forecast_provider = forecast
    result = client.get(root + '/outfits/context', params=inputs(kid), headers=auth(editor))
    assert result.status_code == 401
    assert result.json()['error']['code'] == 'UNAUTHORIZED'


def test_revoked_save_writes_no_plan_or_receipt_and_can_retry_after_consent(client, wardrobe, auth):
    root, users, headers, kid, garments = wardrobe
    enforce(client, users[0], auth)
    draft = plan_body(kid, garments[:2])
    review = client.post(root + '/outfits/review', json=draft, headers=headers)
    payload = dict(draft, input_version=review.json()['input_version'], operation_id='test-operation')
    revoked = withdraw_during_forecast(client, headers)
    result = client.post(root + '/outfits/plans', json=payload, headers=headers)
    assert_withdrawn(revoked, result)
    with client.app.state.session_factory() as db:
        assert db.scalar(select(OutfitPlan)) is None
        assert db.scalar(select(Reservation)) is None

    client.app.state.forecast_provider = None
    enforce(client, users[0], auth)
    receipt = client.get(root + '/outfits/operations/test-operation', headers=headers)
    assert receipt.json()['status'] == 'unknown'
    retry = client.post(root + '/outfits/plans', json=payload, headers=headers)
    assert retry.status_code == 200 and retry.json()['plan']['version'] == 1


@pytest.mark.parametrize('route', ['review', 'candidates', 'backup', 'sharing', 'reuse'])
def test_other_draft_actions_recheck_consent_after_forecast(client, wardrobe, auth, route):
    root, users, headers, kid, garments = wardrobe
    enforce(client, users[0], auth)
    draft = plan_body(kid, garments[:2])
    if route == 'candidates':
        draft.update(replace_id=garments[0]['id'])
    elif route == 'backup':
        draft.update(mode='full')
    elif route == 'sharing':
        _, _, _, other, shared, _, draft = sharing_setup(client, wardrobe)
        draft.update(garment_id=shared[0]['id'], reason='Separate periods', periods=[
            {'child_id': kid['id'], 'start': '08:00', 'end': '12:00'},
            {'child_id': other['id'], 'start': '14:00', 'end': '16:00'}])
    elif route == 'reuse':
        original, _ = save(client, root, headers, draft)
        plan = original.json()['plan']
        route = 'plans/' + plan['id'] + '/reuse'
        draft = inputs(kid, draft_id='fresh', expected_source_version=plan['version'])
    revoked = withdraw_during_forecast(client, headers)
    result = client.post(root + '/outfits/' + route, json=draft, headers=headers)
    assert_withdrawn(revoked, result)

import pytest
from auth.models import Team
from config import settings
from models.chapter import Chapter
from models.novel import Novel
from test.test_auth.test_team_scoping import _auth, _create_member, _login

pytestmark = pytest.mark.skipif(not settings.AUTH_ENABLED, reason='AUTH_ENABLED=true permission suite')


@pytest.mark.asyncio
async def test_direction_and_audit_follow_project_access_and_editor_role(client):
    team = await Team.create(name='direction-team')
    other = await Team.create(name='direction-other')
    owner, _ = await _create_member('direction-owner', team)
    viewer, _ = await _create_member('direction-viewer', team, role='viewer')
    outsider, _ = await _create_member('direction-outsider', other)
    project = await Novel.create(name='Private direction', team_id=team.id, created_by=owner.id)
    chapter = await Chapter.create(novel=project, number=1, name='One', content='Private story')
    path = f'/api/scene/chapter/{chapter.id}/cinematography'
    assert (await client.get(path)).json()['code'] == 401
    viewer_headers = _auth(await _login(client, viewer.username))
    outside_headers = _auth(await _login(client, outsider.username))
    assert (await client.get(path, headers=outside_headers)).json()['code'] == 404
    assert (await client.get(path, headers=viewer_headers)).json()['code'] == 0
    for action in ('plan', 'audit'):
        assert (await client.post(path + '/' + action, headers=viewer_headers)).json()['code'] == 403
        assert (await client.post(path + '/' + action, headers=outside_headers)).json()['code'] == 404

import io
import json
import os
import tempfile
import threading
import time
from unittest.mock import MagicMock, patch

import docker
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings

from challenge.models import Challenge, Lab, UserChallenge
from challenge.views import (
    LAB_BUILD_HASH_LABEL,
    _build_context_hash,
    _ensure_image_built,
    _resolve_build_path,
    _user_lab_lock,
    wait_for_health,
)


class DoItFastDockerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="pw")
        self.client.force_login(self.user)
        self.chal = Challenge.objects.create(
            name="do-it-fast", docker_image="img", docker_port=5050, start_port=1,
            end_port=2, flag="flag{x}", point=100,
        )

    def _mock_run(self, get_client, container_id="abc123", host_port="49153"):
        container = get_client.return_value.containers.run.return_value
        container.id = container_id
        container.ports = {"5050/tcp": [{"HostPort": host_port}]}
        return container

    @patch("challenge.views.get_docker_client")
    def test_start_uses_docker_sdk_and_docker_assigned_port(self, get_client):
        self._mock_run(get_client)
        resp = self.client.post("/challenge/do-it-fast")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["endpoint"], "http://localhost:49153")
        get_client.return_value.containers.run.assert_called_once_with(
            "img", detach=True, ports={"5050/tcp": None}
        )
        user_chal = UserChallenge.objects.get()
        self.assertEqual((user_chal.container_id, user_chal.port, user_chal.is_live), ("abc123", 49153, True))

    @patch("challenge.views.get_docker_client", return_value=None)
    def test_start_without_docker_returns_503(self, _client):
        self.assertEqual(self.client.post("/challenge/do-it-fast").status_code, 503)

    @patch("challenge.views.get_docker_client")
    def test_start_failure_removes_container(self, get_client):
        container = self._mock_run(get_client)
        container.ports = {}  # exited immediately, no port published
        self.assertEqual(self.client.post("/challenge/do-it-fast").status_code, 500)
        container.remove.assert_called_once_with(force=True)
        self.assertFalse(UserChallenge.objects.exists())

    @patch("challenge.views.get_docker_client")
    def test_running_challenge_is_reused(self, get_client):
        UserChallenge.objects.create(user=self.user, challenge=self.chal, container_id="old", port=49000, is_live=True)
        get_client.return_value.containers.get.return_value.status = "running"
        resp = self.client.post("/challenge/do-it-fast")
        self.assertEqual(resp.json()["message"], "already running")
        get_client.return_value.containers.run.assert_not_called()

    @patch("challenge.views.get_docker_client")
    def test_dead_challenge_container_is_replaced(self, get_client):
        UserChallenge.objects.create(user=self.user, challenge=self.chal, container_id="old", port=49000, is_live=True)
        dead = MagicMock(status="exited")
        get_client.return_value.containers.get.return_value = dead
        self._mock_run(get_client, container_id="new")
        resp = self.client.post("/challenge/do-it-fast")
        self.assertEqual(resp.json()["message"], "success")
        dead.remove.assert_called_once_with(force=True)
        self.assertEqual(UserChallenge.objects.get().container_id, "new")

    @patch("challenge.views.get_docker_client")
    def test_missing_challenge_container_is_replaced(self, get_client):
        UserChallenge.objects.create(user=self.user, challenge=self.chal, container_id="gone", port=49000, is_live=True)
        get_client.return_value.containers.get.side_effect = docker.errors.NotFound("x")
        self._mock_run(get_client, container_id="new")
        self.assertEqual(self.client.post("/challenge/do-it-fast").json()["message"], "success")

    @patch("challenge.views.get_docker_client")
    def test_stop_removes_container(self, get_client):
        UserChallenge.objects.create(
            user=self.user, challenge=self.chal, container_id="abc123", port=8001, is_live=True
        )
        container = get_client.return_value.containers.get.return_value
        resp = self.client.delete("/challenge/do-it-fast")
        self.assertEqual(resp.status_code, 200)
        container.remove.assert_called_once_with(force=True)
        self.assertFalse(UserChallenge.objects.get().is_live)

    @patch("challenge.views.get_docker_client", return_value=None)
    def test_stop_without_docker_keeps_challenge_live(self, _client):
        UserChallenge.objects.create(user=self.user, challenge=self.chal, container_id="abc", port=8001, is_live=True)
        self.assertEqual(self.client.delete("/challenge/do-it-fast").status_code, 503)
        self.assertTrue(UserChallenge.objects.get().is_live)

    @patch("challenge.views.get_docker_client")
    def test_stop_error_keeps_challenge_live(self, get_client):
        UserChallenge.objects.create(user=self.user, challenge=self.chal, container_id="abc", port=8001, is_live=True)
        get_client.return_value.containers.get.return_value.remove.side_effect = docker.errors.APIError("boom")
        self.assertEqual(self.client.delete("/challenge/do-it-fast").status_code, 500)
        self.assertTrue(UserChallenge.objects.get().is_live)


class CustomLabPermissionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("bob", password="pw")
        self.staff = User.objects.create_user("admin", password="pw", is_staff=True)
        self.lab = Lab.objects.create(name="mine", build_location="dockerized_labs/xss_lab", port=5006)

    def post(self, url, data=None):
        return self.client.post(url, data=json.dumps(data or {}), content_type="application/json")

    def test_non_staff_cannot_create_update_or_delete(self):
        self.client.force_login(self.user)
        data = {"name": "x", "build_location": "dockerized_labs/xss_lab", "port": 1}
        self.assertEqual(self.post("/challenge/custom-labs/create/", data).status_code, 403)
        self.assertEqual(self.post(f"/challenge/custom-labs/update/{self.lab.id}/", data).status_code, 403)
        self.assertEqual(self.post(f"/challenge/custom-labs/delete/{self.lab.id}/").status_code, 403)
        self.assertTrue(Lab.objects.filter(pk=self.lab.pk).exists())

    def test_non_staff_can_still_list(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/challenge/custom-labs/list/").status_code, 200)

    def test_staff_cannot_use_paths_outside_lab_dirs(self):
        self.client.force_login(self.staff)
        for bad in ("/etc", "../../etc", "dockerized_labs/../pygoat", "introduction"):
            resp = self.post("/challenge/custom-labs/create/", {"name": "evil", "build_location": bad, "port": 80})
            self.assertEqual(resp.status_code, 400, bad)
        self.assertFalse(Lab.objects.filter(name="evil").exists())

    def test_staff_can_create_with_lab_dir(self):
        self.client.force_login(self.staff)
        resp = self.post("/challenge/custom-labs/create/",
                         {"name": "xss2", "build_location": "dockerized_labs/xss_lab", "port": 5006})
        self.assertEqual(resp.status_code, 200)

    def test_custom_labs_button_hidden_for_non_staff(self):
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get("/"), 'id="custom-labs-btn"')
        self.client.force_login(self.staff)
        self.assertContains(self.client.get("/"), 'id="custom-labs-btn"')


class LabContainerTests(TestCase):
    def test_build_path_accepts_shipped_labs(self):
        for lab in ("dockerized_labs/xss_lab", "challenge/labs/bopla_lab"):
            self.assertTrue(os.path.isdir(_resolve_build_path(lab)))

    def test_build_removes_intermediate_containers(self):
        client = MagicMock()
        client.images.get.side_effect = [docker.errors.ImageNotFound("x"), MagicMock()]
        _ensure_image_built(client, "xss_lab", "dockerized_labs/xss_lab")
        kwargs = client.images.build.call_args.kwargs
        self.assertTrue(kwargs["rm"])
        self.assertTrue(kwargs["forcerm"])

    def test_build_refuses_outside_path(self):
        client = MagicMock()
        client.images.get.side_effect = docker.errors.ImageNotFound("x")
        with self.assertRaises(ValueError):
            _ensure_image_built(client, "evil", "/etc")
        client.images.build.assert_not_called()

    def test_unhealthy_new_container_is_removed(self):
        container = MagicMock()
        container.attrs = {"State": {"Health": {"Status": "unhealthy"}}}
        with self.assertRaises(RuntimeError):
            wait_for_health(container)
        container.remove.assert_called_once_with(force=True)

    def test_unhealthy_existing_container_is_only_stopped(self):
        container = MagicMock()
        container.attrs = {"State": {"Health": {"Status": "unhealthy"}}}
        with self.assertRaises(RuntimeError):
            wait_for_health(container, remove_on_failure=False)
        container.stop.assert_called_once()
        container.remove.assert_not_called()

    def test_user_lab_lock_is_exclusive(self):
        order = []
        held = threading.Event()

        def first():
            with _user_lab_lock("dave"):
                held.set()
                time.sleep(0.3)
                order.append("first-done")

        def second():
            held.wait()
            with _user_lab_lock("dave"):
                order.append("second-in")

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(order, ["first-done", "second-in"])


@override_settings(LABS_PER_USER_LIMIT=1)
class LabQuotaTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("carol", password="pw")
        self.client.force_login(self.user)
        Lab.objects.create(name="xss_lab", build_location="dockerized_labs/xss_lab", port=5006)

    def _container(self, name, status):
        c = MagicMock()
        c.name, c.status = name, status
        return c

    @patch("challenge.views.check_traefik_reachable", return_value=True)
    @patch("challenge.views.get_docker_client")
    def test_stopped_labs_do_not_count_toward_limit(self, get_client, _traefik):
        client = get_client.return_value
        client.containers.list.return_value = [self._container("lab-carol-sql_injection_lab", "exited")]
        client.containers.get.side_effect = docker.errors.NotFound("x")
        new = client.containers.create.return_value
        new.attrs = {"State": {"Health": {"Status": "healthy"}}}
        resp = self.client.get("/challenge/start-lab/xss_lab/")
        self.assertEqual(resp.status_code, 200, resp.content)
        new.put_archive.assert_called_once()
        new.start.assert_called_once()

    @patch("challenge.views.check_traefik_reachable", return_value=True)
    @patch("challenge.views.get_docker_client")
    def test_restarted_lab_failing_health_is_not_deleted(self, get_client, _traefik):
        client = get_client.return_value
        client.containers.list.return_value = []
        existing = self._container("lab-carol-xss_lab", "exited")
        existing.attrs = {"State": {"Health": {"Status": "unhealthy"}}}
        client.containers.get.return_value = existing
        resp = self.client.get("/challenge/start-lab/xss_lab/")
        self.assertEqual(resp.status_code, 500)
        existing.start.assert_called_once()
        existing.stop.assert_called_once()
        existing.remove.assert_not_called()
        client.containers.create.assert_not_called()

    @patch("challenge.views.check_traefik_reachable", return_value=True)
    @patch("challenge.views.get_docker_client")
    def test_running_labs_count_toward_limit(self, get_client, _traefik):
        get_client.return_value.containers.list.return_value = [
            self._container("lab-carol-sql_injection_lab", "running")
        ]
        self.assertEqual(self.client.get("/challenge/start-lab/xss_lab/").status_code, 429)


def _image(build_hash=None, image_id="sha256:current"):
    image = MagicMock()
    image.id = image_id
    image.labels = {LAB_BUILD_HASH_LABEL: build_hash} if build_hash else {}
    return image


XSS_LAB = "dockerized_labs/xss_lab"


class LabImageRebuildTests(TestCase):
    def test_build_hash_changes_when_lab_files_change(self):
        with tempfile.TemporaryDirectory() as lab_dir:
            with open(os.path.join(lab_dir, "app.py"), "w") as fh:
                fh.write("print('v1')")
            first = _build_context_hash(lab_dir)
            self.assertEqual(first, _build_context_hash(lab_dir))
            with open(os.path.join(lab_dir, "app.py"), "w") as fh:
                fh.write("print('v2')")
            self.assertNotEqual(first, _build_context_hash(lab_dir))

    def test_build_hash_ignores_python_cache(self):
        with tempfile.TemporaryDirectory() as lab_dir:
            with open(os.path.join(lab_dir, "app.py"), "w") as fh:
                fh.write("print('v1')")
            before = _build_context_hash(lab_dir)
            os.mkdir(os.path.join(lab_dir, "__pycache__"))
            with open(os.path.join(lab_dir, "__pycache__", "app.cpython-311.pyc"), "wb") as fh:
                fh.write(b"\x00")
            self.assertEqual(before, _build_context_hash(lab_dir))

    def test_missing_image_is_built_with_hash_label(self):
        client = MagicMock()
        client.images.get.side_effect = [docker.errors.ImageNotFound("x"), _image()]
        _, built = _ensure_image_built(client, "xss_lab", XSS_LAB)
        self.assertTrue(built)
        labels = client.images.build.call_args.kwargs["labels"]
        self.assertEqual(labels, {LAB_BUILD_HASH_LABEL: _build_context_hash(_resolve_build_path(XSS_LAB))})

    def test_up_to_date_image_is_not_rebuilt(self):
        client = MagicMock()
        current = _image(_build_context_hash(_resolve_build_path(XSS_LAB)))
        client.images.get.return_value = current
        image, built = _ensure_image_built(client, "xss_lab", XSS_LAB)
        self.assertIs(image, current)
        self.assertFalse(built)
        client.images.build.assert_not_called()

    def test_image_from_older_lab_files_is_rebuilt(self):
        client = MagicMock()
        client.images.get.return_value = _image("hash-of-older-files")
        _, built = _ensure_image_built(client, "xss_lab", XSS_LAB)
        self.assertTrue(built)
        kwargs = client.images.build.call_args.kwargs
        self.assertEqual(kwargs["tag"], "xss_lab")
        self.assertTrue(kwargs["rm"])
        self.assertTrue(kwargs["forcerm"])

    def test_image_built_before_hash_labels_is_rebuilt(self):
        client = MagicMock()
        client.images.get.return_value = _image()  # no hash label at all
        _, built = _ensure_image_built(client, "xss_lab", XSS_LAB)
        self.assertTrue(built)
        client.images.build.assert_called_once()

    def test_existing_image_is_kept_when_lab_files_are_unavailable(self):
        client = MagicMock()
        existing = _image("whatever")
        client.images.get.return_value = existing
        image, built = _ensure_image_built(client, "custom_lab", "/not/a/lab/dir")
        self.assertIs(image, existing)
        self.assertFalse(built)
        client.images.build.assert_not_called()


class StartLabImageRefreshTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("erin", password="pw")
        self.client.force_login(self.user)
        Lab.objects.create(name="xss_lab", build_location=XSS_LAB, port=5006)
        self.current = _image(_build_context_hash(_resolve_build_path(XSS_LAB)), "sha256:current")

    def _stopped_container(self, image_id):
        container = MagicMock()
        container.name, container.status = "lab-erin-xss_lab", "exited"
        container.attrs = {"Image": image_id, "State": {"Health": {"Status": "healthy"}}}
        return container

    @patch("challenge.views.check_traefik_reachable", return_value=True)
    @patch("challenge.views.get_docker_client")
    def test_stopped_lab_from_outdated_image_is_replaced(self, get_client, _traefik):
        client = get_client.return_value
        client.images.get.return_value = self.current
        old = self._stopped_container("sha256:older-build")
        client.containers.get.return_value = old
        client.containers.list.return_value = [old]
        new = client.containers.create.return_value
        new.attrs = {"State": {"Health": {"Status": "healthy"}}}
        resp = self.client.get("/challenge/start-lab/xss_lab/")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["status"], "created")
        old.remove.assert_called_once_with(force=True)
        old.start.assert_not_called()
        client.containers.create.assert_called_once()

    @patch("challenge.views.check_traefik_reachable", return_value=True)
    @patch("challenge.views.get_docker_client")
    def test_stopped_lab_from_current_image_is_restarted(self, get_client, _traefik):
        client = get_client.return_value
        client.images.get.return_value = self.current
        existing = self._stopped_container("sha256:current")
        client.containers.get.return_value = existing
        client.containers.list.return_value = [existing]
        resp = self.client.get("/challenge/start-lab/xss_lab/")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["status"], "ready")
        existing.start.assert_called_once()
        existing.remove.assert_not_called()
        client.containers.create.assert_not_called()
        client.images.build.assert_not_called()

    @patch("challenge.views.check_traefik_reachable", return_value=True)
    @patch("challenge.views.get_docker_client")
    def test_running_lab_is_left_alone(self, get_client, _traefik):
        client = get_client.return_value
        running = self._stopped_container("sha256:older-build")
        running.status = "running"
        client.containers.get.return_value = running
        resp = self.client.get("/challenge/start-lab/xss_lab/")
        self.assertEqual(resp.status_code, 200, resp.content)
        running.remove.assert_not_called()
        client.images.build.assert_not_called()


@patch.dict(os.environ, {"PREBUILD_LABS_ON_STARTUP": "true"})
class StartupLabsCommandTests(TestCase):
    def setUp(self):
        Lab.objects.create(name="xss_lab", build_location=XSS_LAB, port=5006)

    def _run(self, client):
        out = io.StringIO()
        with patch("challenge.management.commands.startuplabs.docker.from_env", return_value=client):
            call_command("startuplabs", stdout=out, stderr=io.StringIO())
        return out.getvalue()

    def test_outdated_image_is_rebuilt_on_startup(self):
        client = MagicMock()
        client.images.get.return_value = _image("hash-of-older-files")
        output = self._run(client)
        client.images.build.assert_called_once()
        self.assertTrue(client.images.build.call_args.kwargs["rm"])
        self.assertIn("Built image 'xss_lab'", output)

    def test_up_to_date_image_is_skipped_on_startup(self):
        client = MagicMock()
        client.images.get.return_value = _image(_build_context_hash(_resolve_build_path(XSS_LAB)))
        output = self._run(client)
        client.images.build.assert_not_called()
        self.assertIn("is up to date", output)

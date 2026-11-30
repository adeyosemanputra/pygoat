import os

from django.core.management.base import BaseCommand
import docker

from challenge.models import Lab
from challenge.views import _ensure_image_built


class Command(BaseCommand):
	help = (
		"Prebuilds all lab Docker images on startup when "
		"PREBUILD_LABS_ON_STARTUP is enabled."
	)

	def handle(self, *args, **options):
		prebuild_enabled = os.getenv("PREBUILD_LABS_ON_STARTUP", "false").lower() == "true"
		if not prebuild_enabled:
			self.stdout.write("PREBUILD_LABS_ON_STARTUP is disabled. Skipping prebuild.")
			return

		try:
			client = docker.from_env()
		except Exception as exc:
			self.stderr.write(self.style.ERROR(f"Failed to connect to Docker daemon: {exc}"))
			return

		labs = Lab.objects.all()
		if not labs.exists():
			self.stdout.write("No labs found in database. Nothing to build.")
			return

		for lab in labs:
			image = lab.name
			build_location = lab.build_location
			if not image or not build_location:
				self.stderr.write(self.style.WARNING("Skipping invalid lab entry without name/build_location."))
				continue

			# Builds the image if it's missing or its lab files changed
			self.stdout.write(f"Checking image '{image}'...")
			try:
				_, built = _ensure_image_built(client, image, build_location)
			except Exception as exc:
				self.stderr.write(self.style.ERROR(f"Failed to build image '{image}': {exc}"))
				continue

			if built:
				self.stdout.write(self.style.SUCCESS(f"Built image '{image}' successfully."))
			else:
				self.stdout.write(f"Image '{image}' is up to date. Skipping build.")


import pathlib
import re
import unittest

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


class RequirementsHygieneTests(unittest.TestCase):
    def test_direct_dependencies_have_consistent_exact_versions_or_git_commits(self):
        pins = {}
        for path in sorted(pathlib.Path('.').glob('requirements*.txt')):
            for line in path.read_text(encoding='utf-8').splitlines():
                entry = line.split('#', 1)[0].strip()
                if not entry or entry.startswith('-r '):
                    continue
                with self.subTest(path=path, requirement=entry):
                    requirement = Requirement(entry)
                    if requirement.url:
                        self.assertRegex(requirement.url, r'^git\+https://[^@\s]+@[0-9a-f]{40}$')
                        pin = requirement.url
                    else:
                        versions = list(requirement.specifier)
                        self.assertEqual(len(versions), 1, 'direct dependency needs one exact version')
                        self.assertEqual(versions[0].operator, '==')
                        self.assertNotIn('*', versions[0].version)
                        pin = str(requirement.specifier)
                    name = canonicalize_name(requirement.name)
                    self.assertEqual(pins.setdefault(name, pin), pin, 'duplicate pins must agree')

    def test_linux_reference_lock_matches_canonical_direct_pins(self):
        lock = pathlib.Path('requirements-linux-py311.lock')
        locked = {}
        locked_sources = set()
        manifests = ('requirements.txt', 'requirements-dev.txt', 'requirements-build.txt', 'requirements-google.txt')
        current_package = None
        for line in lock.read_text(encoding='utf-8').splitlines():
            entry, _, annotation = line.partition('#')
            if not entry.strip():
                # uv annotates direct inputs under their package, including shared pins.
                parts = annotation.split()
                if parts[-2:-1] == ['-r'] and parts[-1] in manifests:
                    locked_sources.add((parts[-1], current_package))
                continue
            requirement = Requirement(entry.strip())
            current_package = canonicalize_name(requirement.name)
            with self.subTest(locked=current_package):
                self.assertNotIn(current_package, locked)
                self.assertIsNone(requirement.marker)
                if requirement.url:
                    self.assertRegex(requirement.url, r'^git\+https://[^@\s]+@[0-9a-f]{40}$')
                else:
                    self.assertRegex(str(requirement.specifier), r'^==[^*,]+$')
                locked[current_package] = requirement

        direct_sources = set()
        for filename in manifests:
            for line in pathlib.Path(filename).read_text(encoding='utf-8').splitlines():
                entry = line.split('#', 1)[0].strip()
                if not entry or entry.startswith('-r '):
                    continue
                direct = Requirement(entry)
                name = canonicalize_name(direct.name)
                direct_sources.add((filename, name))
                with self.subTest(path=filename, requirement=name):
                    self.assertIn(name, locked)
                    self.assertEqual(locked[name].url, direct.url)
                    self.assertEqual(locked[name].specifier, direct.specifier)

        self.assertEqual(locked_sources, direct_sources, 'regenerate after changing direct inputs')

    def _runtime_requirements(self) -> list[str]:
        lines = pathlib.Path('requirements.txt').read_text(encoding='utf-8').splitlines()
        entries: list[str] = []
        for line in lines:
            normalized = line.split('#', 1)[0].strip()
            if not normalized:
                continue
            entries.append(normalized)
        return entries

    def _runtime_internal_git_pins(self) -> dict[str, str]:
        pin_pattern = re.compile(
            r'^[A-Za-z0-9_.-]+(?:\[[^\]]+\])?\s+@\s+'
            r'git\+https://github\.com/hexafe/(?P<repo>[A-Za-z0-9_.-]+)\.git@'
            r'(?P<sha>[0-9a-f]{40})$'
        )
        pins: dict[str, str] = {}
        for entry in self._runtime_requirements():
            match = pin_pattern.match(entry)
            if match:
                pins[match.group('repo')] = match.group('sha')
        return pins

    def _ci_internal_security_checkout_refs(self) -> dict[str, str]:
        workflow_text = pathlib.Path('.github/workflows/ci.yml').read_text(encoding='utf-8')
        checkout_pattern = re.compile(
            r'repository:\s+hexafe/(?P<repo>[A-Za-z0-9_.-]+)\s*\n'
            r'\s+ref:\s+(?P<sha>[0-9a-f]{40})'
        )
        return {
            match.group('repo'): match.group('sha')
            for match in checkout_pattern.finditer(workflow_text)
        }

    def test_requirements_files_use_utf8_and_lf(self):
        for path in [
            pathlib.Path('requirements.txt'),
            pathlib.Path('requirements-dev.txt'),
            pathlib.Path('requirements-build.txt'),
            pathlib.Path('requirements-google.txt'),
            pathlib.Path('requirements-ocr.txt'),
            pathlib.Path('requirements-ocr-benchmark.txt'),
        ]:
            content = path.read_text(encoding='utf-8')
            self.assertNotIn('\r\n', content, f'{path} must use LF newlines')

    def test_split_requirements_file_roles(self):
        runtime = pathlib.Path('requirements.txt').read_text(encoding='utf-8')
        dev = pathlib.Path('requirements-dev.txt').read_text(encoding='utf-8')
        build = pathlib.Path('requirements-build.txt').read_text(encoding='utf-8')

        self.assertIn('PyQt6', runtime)
        self.assertNotIn('pyinstaller', runtime.lower())
        self.assertIn('-r requirements.txt', dev)
        self.assertIn('pytest', dev.lower())
        self.assertIn('-r requirements.txt', build)
        self.assertIn('pyinstaller', build.lower())
        self.assertIn('rapidocr', pathlib.Path('requirements-ocr.txt').read_text(encoding='utf-8').lower())
        self.assertIn('onnxruntime', pathlib.Path('requirements-ocr.txt').read_text(encoding='utf-8').lower())
        ocr_names = {canonicalize_name(Requirement(line).name) for line in
                     pathlib.Path('requirements-ocr.txt').read_text(encoding='utf-8').splitlines()
                     if line.strip() and not line.startswith(('#', '-r '))}
        benchmark_names = {canonicalize_name(Requirement(line).name) for line in
                           pathlib.Path('requirements-ocr-benchmark.txt').read_text(encoding='utf-8').splitlines()
                           if line.strip() and not line.startswith(('#', '-r '))}
        self.assertNotIn('openvino', ocr_names)
        self.assertIn('openvino', benchmark_names)
        self.assertIn('opencv-python', pathlib.Path('requirements-ocr.txt').read_text(encoding='utf-8').lower())

    def test_google_sign_in_uses_an_opt_in_manifest_and_stays_in_packaged_builds(self):
        manifests = [pathlib.Path(name) for name in ('requirements.txt', 'requirements-dev.txt')]
        for path in manifests:
            contents = path.read_text(encoding='utf-8')
            self.assertNotIn('google-auth-oauthlib', contents)
            self.assertNotIn('requirements-google.txt', contents)
        build = pathlib.Path('requirements-build.txt').read_text(encoding='utf-8')
        self.assertIn('-r requirements-google.txt', build.splitlines())
        optional = pathlib.Path('requirements-google.txt').read_text(encoding='utf-8')
        self.assertIn('google-auth-oauthlib==1.5.0', optional.splitlines())

    def test_runtime_requirements_pin_pyqt_wrapper_and_qt_payload_together(self):
        runtime_entries = self._runtime_requirements()

        self.assertIn('PyQt6==6.6.1', runtime_entries)
        self.assertIn('PyQt6-Qt6==6.6.1', runtime_entries)
        self.assertNotIn('PyQt6>=6.6.1,<6.7', runtime_entries)

    def test_runtime_requirements_do_not_include_google_api_python_client(self):
        runtime_entries = self._runtime_requirements()
        self.assertFalse(
            any(entry.lower().startswith('google-api-python-client') for entry in runtime_entries),
            'google-api-python-client should not be in requirements.txt without runtime imports',
        )

    def test_runtime_requirements_pin_hexafe_groupstats_to_public_git_source(self):
        runtime_entries = self._runtime_requirements()
        matches = [entry for entry in runtime_entries if entry.lower().startswith('hexafe-groupstats @ ')]

        self.assertEqual(matches, [
            'hexafe-groupstats @ git+https://github.com/hexafe/hexafe-groupstats.git@14cc60e7412fa2647a8906f3f8833d0d789fc552'
        ])

    def test_runtime_requirements_pin_hexafe_plotstats_to_public_git_source(self):
        runtime_entries = self._runtime_requirements()
        matches = [
            entry
            for entry in runtime_entries
            if entry.lower().startswith('hexafe-plotstats @ ')
        ]

        self.assertEqual(matches, [
            'hexafe-plotstats @ git+https://github.com/hexafe/hexafe-plotstats.git@1e2c72107d342f44a37e5fb78d7d76992ea60315'
        ])

    def test_runtime_requirements_do_not_install_pandas(self):
        runtime_entries = self._runtime_requirements()
        self.assertFalse(
            any(
                entry.lower().startswith('pandas')
                or entry.lower().startswith('hexafe-groupstats[pandas]')
                or entry.lower().startswith('hexafe-plotstats[pandas]')
                for entry in runtime_entries
            ),
            'pandas must not be a runtime dependency or package extra',
        )

    def test_runtime_source_has_no_top_level_pandas_imports(self):
        runtime_paths = [
            *pathlib.Path('src/metroliza').rglob('*.py'),
            *pathlib.Path('scripts').glob('*.py'),
        ]
        offenders: list[str] = []
        import_pattern = re.compile(r'^(?:import\s+pandas\b|from\s+pandas\b)', re.MULTILINE)
        for path in runtime_paths:
            if import_pattern.search(path.read_text(encoding='utf-8')):
                offenders.append(str(path))

        self.assertEqual(offenders, [])

    def test_runtime_requirements_pin_oznak_to_public_git_source(self):
        runtime_entries = self._runtime_requirements()
        matches = [entry for entry in runtime_entries if entry.lower().startswith('oznak @ ')]

        self.assertEqual(matches, [
            'oznak @ git+https://github.com/hexafe/oznak.git@ed51580dfdec9f91f6320c7937af6d65dd5a1290'
        ])

    def test_ci_security_audit_checks_same_internal_commits_as_runtime_requirements(self):
        runtime_pins = self._runtime_internal_git_pins()
        ci_checkout_refs = self._ci_internal_security_checkout_refs()
        audited_repos = {'hexafe-groupstats', 'hexafe-plotstats', 'oznak'}

        self.assertEqual(audited_repos, set(ci_checkout_refs) & audited_repos)
        self.assertEqual(audited_repos, set(runtime_pins) & audited_repos)
        self.assertEqual(
            {repo: runtime_pins[repo] for repo in sorted(audited_repos)},
            {repo: ci_checkout_refs[repo] for repo in sorted(audited_repos)},
        )

    def test_runtime_requirements_do_not_rely_on_local_hexafe_groupstats_path(self):
        runtime_text = pathlib.Path('requirements.txt').read_text(encoding='utf-8')

        self.assertNotIn('git+ssh://git@github.com/hexafe/hexafe-groupstats.git', runtime_text)
        self.assertNotIn('../hexafe-groupstats', runtime_text)
        self.assertNotRegex(runtime_text, re.compile(r'(^|\s)-e\s+.+hexafe-groupstats', re.MULTILINE))

    def test_runtime_requirements_do_not_rely_on_local_hexafe_plotstats_path(self):
        runtime_text = pathlib.Path('requirements.txt').read_text(encoding='utf-8')

        self.assertNotIn('git+ssh://git@github.com/hexafe/hexafe-plotstats.git', runtime_text)
        self.assertNotIn('../hexafe-plotstats', runtime_text)
        self.assertNotRegex(runtime_text, re.compile(r'(^|\s)-e\s+.+hexafe-plotstats', re.MULTILINE))

    def test_runtime_requirements_do_not_rely_on_local_oznak_path(self):
        runtime_text = pathlib.Path('requirements.txt').read_text(encoding='utf-8')

        self.assertNotIn('git+ssh://git@github.com/hexafe/oznak.git', runtime_text)
        self.assertNotIn('../oznak', runtime_text)
        self.assertNotRegex(runtime_text, re.compile(r'(^|\s)-e\s+.+oznak', re.MULTILINE))

    def test_oznak_integration_plan_matches_runtime_pin_status(self):
        runtime_text = pathlib.Path('requirements.txt').read_text(encoding='utf-8').lower()
        roadmap_text = pathlib.Path(
            'docs/roadmaps/OZNAK_METROLIZA_INTEGRATION_AUDIT_PLAN.md'
        ).read_text(encoding='utf-8')

        if 'oznak @ ' not in runtime_text:
            self.skipTest('Oznak is not pinned in runtime requirements')

        self.assertIn('Metroliza now pins Oznak from Git in `requirements.txt`', roadmap_text)
        self.assertNotIn('Metroliza does not pin Oznak yet', roadmap_text)


if __name__ == '__main__':
    unittest.main()

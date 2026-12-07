import unittest
from dataclasses import replace
from datetime import datetime, timezone

from dichiarazioni_pubbliche.daily_auto_editor import (
    Record, SENATE, official_person_verified, signed_dossier,
)
from dichiarazioni_pubbliche.public_schema import validate_dossier
from dichiarazioni_pubbliche.reviewer_identity_authority import (
    LocalFileReviewerIdentityAuthority, provision_reviewer_credential,
)
from pathlib import Path
from tempfile import TemporaryDirectory


class DailyAutoEditorTests(unittest.TestCase):
    def setUp(self):
        from hashlib import sha256
        def digest(s):
            return sha256(s.encode()).hexdigest()
        self.text = 'Introduzione. Tuteliamo gli animali.'
        self.profile = replace(SENATE, offset=14, quote_length=22,
                               quote_sha256=digest('Tuteliamo gli animali.'))
        self.row = Record(self.profile, self.text, 'Tuteliamo gli animali.', 'rights:current',
                          '2026-12-04T00:00:00+00:00')
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        provision_reviewer_credential(directory.name, credential_id='dp-auto',
                                      actor_ref='dp-auto', key_version='v1')
        self.authority = LocalFileReviewerIdentityAuthority(directory.name)
        self.authority_root = Path(directory.name)
        self.now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)

    def test_exact_low_risk_quote_has_a_valid_dossier_and_authenticated_receipt(self):
        dossier, event, receipt = signed_dossier(self.row, self.authority, self.now)
        validate_dossier(dossier)
        self.assertIn('«Tuteliamo gli animali.»', dossier['finding']['rationale'])
        self.assertEqual(dossier['finding']['assessment'], 'OPINION')
        self.assertEqual(event.actor_ref, 'dp-auto')
        self.assertEqual(self.authority.resolve(receipt).record_version, event.record_version)

    def test_person_is_bound_by_the_card_or_by_the_official_sitting_record(self):
        self.assertTrue(official_person_verified(
            'Scheda di attività Cristina Tajani', surname='Tajani', display_name='Tajani'))
        self.assertTrue(official_person_verified(
            None, surname='Tajani', display_name='Tajani'))
        self.assertFalse(official_person_verified(
            None, surname='Tajani', display_name='Pucciarelli'))
        self.assertFalse(official_person_verified(
            None, surname='Tajani', display_name=''))
        self.assertFalse(official_person_verified(
            'Scheda di attività Pucciarelli', surname='Tajani', display_name='Tajani'))

    def test_refuses_private_contact_even_in_editorial_explanation(self):
        profile = replace(self.profile, reason='Contatto privato: nome@example.org')
        with self.assertRaisesRegex(ValueError, 'DP_AUTO_PRIVACY_HOLD'):
            signed_dossier(replace(self.row, profile=profile), self.authority, self.now)

    def test_refuses_wrong_words_offset_or_actor(self):
        for record in (
            replace(self.row, quote='Tuteliamo altri animali.'),
            replace(self.row, profile=replace(self.profile, offset=13)),
        ):
            with self.assertRaisesRegex(ValueError, 'DP_AUTO_QUOTE_MISMATCH'):
                signed_dossier(record, self.authority, self.now)
        self.authority.revoke('dp-auto')
        with self.assertRaisesRegex(ValueError, 'REVIEWER_CREDENTIAL_REVOKED'):
            signed_dossier(self.row, self.authority, self.now)


    def test_missing_reviewer_credential_fails_instead_of_emptying_the_projection(self):
        from dichiarazioni_pubbliche.daily_source_editor import project_candidates
        with TemporaryDirectory() as empty:
            for root in (None, Path(empty)):
                with self.assertRaisesRegex(ValueError, 'DP_AUTO_REVIEWER_CREDENTIAL_MISSING'):
                    project_candidates(None, root)

    def test_capture_error_reports_only_known_codes_and_keeps_rows_private(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        from dichiarazioni_pubbliche import daily_source_editor as editor
        from dichiarazioni_pubbliche.capture_pipeline import CapturePipelineError
        output = StringIO()
        with patch.object(editor, "DailyStore") as store, \
                patch.object(editor, "publish_row", side_effect=[
                    CapturePipelineError("BODY_FILE_MISSING"),
                    CapturePipelineError("BODY_FILE_HASH_MISMATCH"),
                    CapturePipelineError("PRIVATE_VALUE"),
                ]), redirect_stderr(output):
            store.return_value.read_statements.return_value = [{"id": str(n)} for n in range(3)]
            self.assertEqual(editor.project_candidates(None, self.authority_root), [])
        self.assertEqual(output.getvalue().splitlines(), [
            "BODY_FILE_MISSING", "BODY_FILE_HASH_MISMATCH", "CapturePipelineError",
        ])

    def test_expired_clearance_is_renewed_under_the_same_policy(self):
        from datetime import timedelta
        from types import SimpleNamespace
        from unittest import mock
        from dichiarazioni_pubbliche import daily_auto_editor as editor
        expired = SimpleNamespace(id='old', rights_status='CLEARED', policy_version=editor.POLICY,
                                  expires_at=(self.now - timedelta(days=1)).isoformat())
        renewed = []

        class Store:
            def __init__(self, url):
                pass

            def read_current(self, subject):
                return expired

            def record_rights(self, **fields):
                renewed.append(fields)
                return SimpleNamespace(
                    id='new', rights_status='CLEARED', policy_version=fields['policy_version'],
                    reviewer_ref=fields['reviewer_ref'], rights_receipt_ref=fields['rights_receipt_ref'],
                    reviewed_at=fields['reviewed_at'], expires_at=fields['expires_at'],
                    permitted_uses=fields['permitted_uses'])

        with mock.patch.object(editor, 'PrivateRightsRegistryStore', Store):
            _, current = editor._rights('postgresql://unused', self.now, prepare=True)
        self.assertEqual(len(renewed), 1)
        self.assertEqual(renewed[0]['supersedes_record_id'], 'old')
        self.assertEqual(current.id, 'new')

    def test_revoked_disputed_or_unexpired_rights_are_not_renewed(self):
        from datetime import timedelta
        from types import SimpleNamespace
        from unittest import mock
        from dichiarazioni_pubbliche import daily_auto_editor as editor
        later = (self.now + timedelta(days=1)).isoformat()
        earlier = (self.now - timedelta(days=1)).isoformat()
        for status, expires in (('REVOKED', earlier), ('DISPUTED', earlier), ('CLEARED', later)):
            record = SimpleNamespace(id='old', rights_status=status, policy_version=editor.POLICY,
                                     reviewer_ref='other', rights_receipt_ref='', reviewed_at=earlier,
                                     expires_at=expires, permitted_uses=())
            store = mock.Mock(**{'read_current.return_value': record})
            with self.subTest(status=status), \
                    mock.patch.object(editor, 'PrivateRightsRegistryStore', return_value=store):
                with self.assertRaisesRegex(ValueError, 'RIGHTS_NOT_CURRENT'):
                    editor._rights('postgresql://unused', self.now, prepare=True)
                store.record_rights.assert_not_called()

    def _pinned(self, earlier_events, holds=(), blockers=(), rights_error=None):
        from types import SimpleNamespace
        from unittest import mock
        from dichiarazioni_pubbliche import daily_auto_editor as editor
        rights = SimpleNamespace(id='rights:renewed', reviewed_at=self.row.reviewed_at)
        cap = SimpleNamespace(id='capture', text_sha256='sha')
        chain = {'events': tuple(earlier_events)}
        appended = []

        class Ledger:
            def __init__(self, url):
                pass

            def replay_attested_chain(self, record_id, authority):
                return SimpleNamespace(events=chain['events'], blockers=blockers, authority_verified=True)

            def append_attested_event(self, event, **kwargs):
                appended.append(event)
                chain['events'] += (event,)

        challenge = mock.Mock()
        challenge.current_hold.side_effect = lambda statement, version: version in holds
        registry = mock.Mock(**{'read_current.return_value': rights})
        rights_check = mock.Mock(return_value=(registry, rights))
        if rights_error is not None:
            rights_check.side_effect = rights_error
        with mock.patch.object(editor, 'SENATE', self.profile):
            row = editor._row(cap, self.row.quote)
            daily = mock.Mock(**{'read_statement.return_value': row,
                                 'read_capture_metadata.return_value': {'text_sha256': 'sha'}})
            with mock.patch.multiple(
                editor, DailyStore=mock.Mock(return_value=daily),
                _rights=rights_check,
                read_official_speech=mock.Mock(return_value=self.text),
                _capture=mock.Mock(return_value=cap), _privacy_review=mock.Mock(),
                PublicStatementChallengeStore=mock.Mock(return_value=challenge),
                PublicationReviewPersistenceStore=Ledger,
            ):
                dossiers = editor._pinned_senate_dossier(None, self.authority_root)
        return dossiers, appended

    def test_renewed_rights_chain_a_new_review_after_the_earlier_one(self):
        old = signed_dossier(self.row, self.authority, self.now)[1]
        dossiers, appended = self._pinned([old])
        self.assertEqual(len(dossiers), 1)
        self.assertEqual(len(appended), 1)
        self.assertEqual(appended[0].previous_event_id, old.event_id)
        self.assertEqual(appended[0].sequence, old.sequence + 1)

    def test_challenge_on_an_earlier_version_still_holds_after_renewal(self):
        old = signed_dossier(self.row, self.authority, self.now)[1]
        dossiers, appended = self._pinned([old], holds={old.record_version})
        self.assertEqual(dossiers, [])
        self.assertEqual(appended, [])

    def test_pinned_senate_source_failure_fails_the_projection(self):
        from unittest import mock
        from dichiarazioni_pubbliche import daily_auto_editor as editor
        daily = mock.Mock(**{'read_statement.return_value': {'id': SENATE.statement_id}})
        with mock.patch.multiple(
            editor, DailyStore=mock.Mock(return_value=daily),
            _rights=mock.Mock(return_value=(mock.Mock(), mock.Mock())),
            read_official_speech=mock.Mock(side_effect=OSError('Senato unreachable')),
        ):
            with self.assertRaisesRegex(RuntimeError, 'DP_AUTO_SENATE_DOSSIER_FAILED: OSError'):
                editor._pinned_senate_dossier(None, self.authority_root)

    def test_missing_reviewer_credential_fails_the_pinned_projection(self):
        from dichiarazioni_pubbliche import daily_auto_editor as editor
        with TemporaryDirectory() as empty:
            with self.assertRaisesRegex(ValueError, 'DP_AUTO_REVIEWER_CREDENTIAL_MISSING'):
                editor._pinned_senate_dossier(None, Path(empty))

    def test_missing_pinned_statement_is_a_legitimate_empty_dossier(self):
        from unittest import mock
        from dichiarazioni_pubbliche import daily_auto_editor as editor
        daily = mock.Mock(**{'read_statement.return_value': None})
        with mock.patch.object(editor, 'DailyStore', return_value=daily):
            self.assertEqual(editor._pinned_senate_dossier(None, self.authority_root), [])

    def test_expired_rights_keep_the_pinned_dossier_out_without_failing_export(self):
        dossiers, appended = self._pinned(
            [], rights_error=ValueError('DP_AUTO_RIGHTS_NOT_CURRENT'),
        )
        self.assertEqual(dossiers, [])
        self.assertEqual(appended, [])

    def test_broken_review_chain_fails_the_pinned_projection(self):
        with self.assertRaisesRegex(
            RuntimeError, 'DP_AUTO_SENATE_DOSSIER_FAILED: DP_AUTO_REVIEW_CHAIN_BLOCKED',
        ):
            self._pinned([], blockers=('invalid chain',))

    def test_export_does_not_write_the_bundle_when_the_daily_projection_fails(self):
        import sys
        from unittest import mock
        from dichiarazioni_pubbliche import daily_publication as publication
        write = mock.Mock()
        with mock.patch.multiple(
            publication, ProductionPublicProjectionStore=mock.Mock(),
            build_public_projection=mock.Mock(return_value={'dossiers': []}),
            project_daily_dossiers=mock.Mock(side_effect=RuntimeError('DP_AUTO_REVIEWER_CREDENTIAL_MISSING')),
            write_public_bundle=write,
        ), mock.patch.object(sys, 'argv', ['daily_publication', '--output', 'unused']):
            with self.assertRaisesRegex(RuntimeError, 'DP_AUTO_REVIEWER_CREDENTIAL_MISSING'):
                publication.main()
        write.assert_not_called()


class DailyPrivacyPolicyRenewalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.test_privacy_decision_persistence import PrivacyDecisionPersistencePostgresTests

        cls.postgres_fixture = PrivacyDecisionPersistencePostgresTests
        cls.postgres_fixture.setUpClass()
        cls.store = cls.postgres_fixture.migration_store

    @classmethod
    def tearDownClass(cls):
        cls.postgres_fixture.tearDownClass()

    def test_pinned_senate_re_reviews_policy_change_during_export(self):
        from unittest.mock import patch
        import dichiarazioni_pubbliche.privacy_decision_persistence as privacy_persistence
        from dichiarazioni_pubbliche import daily_auto_editor as editor

        profile = replace(SENATE, did=674, statement_id="statement:dp674:policy-version")
        record = Record(
            profile, "Testo ufficiale.", "Testo.", "rights:current",
            datetime(2026, 12, 4, tzinfo=timezone.utc).isoformat(),
        )
        lineage = dict(
            subject_ref="person:senato:674", record_ref=profile.statement_id,
            field_name="speaker_name",
        )
        with patch.object(editor, "PrivacyPublicationDecisionStore", return_value=self.store):
            editor._privacy_review(None, record, prepare=True)
            first = self.store._load_lineage(**lineage)[-1]
            with patch.object(
                privacy_persistence, "PRIVACY_POLICY_VERSION", "privacy-minimization-v2-test"
            ):
                editor._privacy_review(None, record)
                latest = self.store._load_lineage(**lineage)[-1]
                self.assertEqual(latest.supersedes_decision_id, first.decision_id)
                self.assertEqual(latest.privacy_policy_version, "privacy-minimization-v2-test")
                editor._privacy_review(None, record)
                self.assertEqual(self.store._load_lineage(**lineage)[-1], latest)

    def test_source_candidate_re_reviews_policy_change_during_export(self):
        from unittest.mock import patch
        import dichiarazioni_pubbliche.privacy_decision_persistence as privacy_persistence
        from dichiarazioni_pubbliche import daily_source_editor as editor
        from tests.test_dp638_general_editor import candidate

        record = replace(
            candidate(), statement_id="statement:dp674:source-policy", speaker_name="Persona DP674"
        )
        lineage = dict(
            subject_ref=record.person_id, record_ref=record.statement_id,
            field_name="normalized_claim",
        )
        with patch.object(editor, "PrivacyPublicationDecisionStore", return_value=self.store):
            editor._privacy(None, record, record.version)
            first = self.store._load_lineage(**lineage)[-1]
            with patch.object(
                privacy_persistence, "PRIVACY_POLICY_VERSION", "privacy-minimization-v2-test"
            ):
                editor._privacy(None, record, record.version)
                latest = self.store._load_lineage(**lineage)[-1]
                self.assertEqual(latest.supersedes_decision_id, first.decision_id)
                self.assertEqual(latest.privacy_policy_version, "privacy-minimization-v2-test")
                editor._privacy(None, record, record.version)
                self.assertEqual(self.store._load_lineage(**lineage)[-1], latest)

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
        from pathlib import Path
        from dichiarazioni_pubbliche.daily_source_editor import project_candidates
        with TemporaryDirectory() as empty:
            for root in (None, Path(empty)):
                with self.assertRaisesRegex(RuntimeError, 'DP_AUTO_REVIEWER_CREDENTIAL_MISSING'):
                    project_candidates(None, root)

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

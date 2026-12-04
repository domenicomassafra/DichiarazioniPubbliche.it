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

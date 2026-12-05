from unittest.mock import patch
import fakeredis
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from . import views
from .models import Koltuk, Rezervasyon, Sefer
from django.utils import timezone  

User = get_user_model()


class BiletAPITestCase(APITestCase):
    def setUp(self):
        # Testler için iki farklı kullanıcı oluşturuyoruz
        self.user_a = User.objects.create_user(username='kullanici_a', password='sifre123')
        self.user_b = User.objects.create_user(username='kullanici_b', password='sifre123')

        # Koltuğun bağlı olacağı örnek bir sefer oluşturuyoruz
        self.sefer = Sefer.objects.create(
            kalkis_yeri='Gaziantep',
            varis_yeri='Konya',
            hangi_otobus='Test Turizm',
            kalkis_zamani=timezone.now()
        )

        # Boş bir koltuk oluşturuyoruz
        self.koltuk = Koltuk.objects.create(
            sefer=self.sefer,
            koltuk_no='A1',
            koltuk_tipi='Tekli Cam Kenarı',
            bilet_fiyati=100,
            koltuk_durumu=True
        )

        # Her testten önce temiz bir sahte Redis başlatıyoruz
        self.fake_redis = fakeredis.FakeRedis(decode_responses=True)
        self.redis_patcher = patch.object(views, 'redis_client', self.fake_redis)
        self.redis_patcher.start()

        # URL'ler
        self.rezerve_url = reverse('koltuk_rezerve_et', kwargs={'koltuk_id': self.koltuk.id})
        self.satin_al_url = reverse('satin_al', kwargs={'koltuk_id': self.koltuk.id})
        self.biletlerim_url = reverse('biletlerim')

    def tearDown(self):
        # Her test bitince Redis yamasını kapatıyoruz
        self.redis_patcher.stop()

    def test_1_baskasinin_rezerve_ettigi_koltuk_satin_alinamaz(self):
        """A kullanıcısı rezerve eder, B kullanıcısı satın almaya çalışır -> 403 Forbidden dönmeli."""
        # A kullanıcısı giriş yapar ve rezerve eder
        self.client.force_authenticate(user=self.user_a)
        res_rezerve = self.client.post(self.rezerve_url)
        self.assertEqual(res_rezerve.status_code, status.HTTP_201_CREATED)

        # B kullanıcısı giriş yapar ve A'nın koltuğunu satın almaya çalışır
        self.client.force_authenticate(user=self.user_b)
        res_satin_al = self.client.post(self.satin_al_url)
        self.assertEqual(res_satin_al.status_code, status.HTTP_403_FORBIDDEN)

        # Koltuk hala satılmamış olmalı
        self.koltuk.refresh_from_db()
        self.assertTrue(self.koltuk.koltuk_durumu)

    def test_2_sure_dolunca_satin_alinamaz(self):
        """Redis kilidi silindiğinde (10 dk dolduğunda) satın alma -> 400 Bad Request dönmeli."""
        self.client.force_authenticate(user=self.user_a)
        res_rezerve = self.client.post(self.rezerve_url)
        self.assertEqual(res_rezerve.status_code, status.HTTP_201_CREATED)

        # 10 dakikanın dolmasını simüle etmek için Redis'teki kilidi siliyoruz
        self.fake_redis.delete(f"koltuk_kilit_{self.koltuk.id}")

        # Süre dolduktan sonra satın almaya çalışır
        res_satin_al = self.client.post(self.satin_al_url)
        self.assertEqual(res_satin_al.status_code, status.HTTP_400_BAD_REQUEST)

        # Koltuk hala boş kalmalı
        self.koltuk.refresh_from_db()
        self.assertTrue(self.koltuk.koltuk_durumu)

    def test_3_ayni_koltuk_iki_kisiye_rezerve_edilemez(self):
        """Aynı koltuğa iki rezervasyon isteği -> İlki 201, ikincisi 409 Conflict dönmeli."""
        # A kullanıcısı rezerve eder
        self.client.force_authenticate(user=self.user_a)
        res_1 = self.client.post(self.rezerve_url)
        self.assertEqual(res_1.status_code, status.HTTP_201_CREATED)

        # B kullanıcısı aynı koltuğu rezerve etmeye çalışır
        self.client.force_authenticate(user=self.user_b)
        res_2 = self.client.post(self.rezerve_url)
        self.assertEqual(res_2.status_code, status.HTTP_409_CONFLICT)

    def test_4_basarili_rezervasyon_ve_satin_alma_akisi(self):
        """A kullanıcısı rezerve edip satın aldığında koltuk kapanmalı ve biletlerim'de görünmeli."""
        self.client.force_authenticate(user=self.user_a)

        res_rezerve = self.client.post(self.rezerve_url)
        self.assertEqual(res_rezerve.status_code, status.HTTP_201_CREATED)

        with self.captureOnCommitCallbacks(execute=True):
            res_satin_al = self.client.post(self.satin_al_url)
        self.assertEqual(res_satin_al.status_code, status.HTTP_200_OK)

        # Koltuk artık dolu (False) olmalı ve Redis kilidi temizlenmiş olmalı
        self.koltuk.refresh_from_db()
        self.assertFalse(self.koltuk.koltuk_durumu)
        self.assertIsNone(self.fake_redis.get(f"koltuk_kilit_{self.koltuk.id}"))

        # Biletlerim ucunda onaylandı olarak görünmeli
        res_biletler = self.client.get(self.biletlerim_url)
        self.assertEqual(res_biletler.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_biletler.data['biletlerim']), 1)
        self.assertEqual(res_biletler.data['biletlerim'][0]['durum'], 'onaylandi')
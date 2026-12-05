import os
from datetime import timedelta
import redis
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from .models import Koltuk, Rezervasyon

# Redis bağlantısını .env ortam değişkenlerinden okuyoruz (tanımlı değilse varsayılan localhost:6379 kullanır)
redis_client = redis.Redis(
    host=os.getenv('REDIS_HOST', 'localhost'),
    port=int(os.getenv('REDIS_PORT', 6379)),
    db=0,
    decode_responses=True
)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def koltuk_rezerve_et(request, koltuk_id):
    kilit_anahtari = f"koltuk_kilit_{koltuk_id}"

    # 1. ADIM: Atomik Redis Kilidi (Veritabanını yormadan ve race condition olmadan kapıdan çeviriyoruz)
    # nx=True: Anahtar yoksa yazar ve True döner; zaten varsa dokunmaz ve False döner.
    # ex=600: Kilidi 10 dakikalığına (600 saniye) ayarlar.
    # Değer olarak "kilitli" yerine request.user.id yazıyoruz ki kimin kilitlediğini bilelim.
    kilit_alindi = redis_client.set(kilit_anahtari, str(request.user.id), nx=True, ex=600)
    if not kilit_alindi:
        # ttl() anahtar tam o an silinirse -2 dönebilir; eksi süre göstermemek için max(..., 0) kullanıyoruz.
        kalan_sure = max(redis_client.ttl(kilit_anahtari), 0)
        dakika = kalan_sure // 60
        saniye = kalan_sure % 60

        # Kilidi tutan kişi isteği atan kullanıcının kendisi mi, yoksa başka biri mi?
        mevcut_sahip = redis_client.get(kilit_anahtari)
        if mevcut_sahip and str(mevcut_sahip) == str(request.user.id):
            mesaj = f'Bu koltuk zaten sizin sepetinizde. Satın almak için {dakika} dakika {saniye} saniyeniz kaldı.'
        else:
            mesaj = f'Koltuk şu an başka birinin sepetinde. Lütfen {dakika} dakika {saniye} saniye sonra tekrar deneyin.'

        return Response({'hata': mesaj}, status=status.HTTP_409_CONFLICT)

    # 2. ADIM: Veritabanı Kilidi (Pessimistic Lock)
    # Redis kilidini aldık; eğer veritabanı aşamasında bir hata çıkarsa kilidi mutlaka geri silmeliyiz.
    try:
        with transaction.atomic():
            koltuk = Koltuk.objects.select_for_update().get(id=koltuk_id)

            # Koltuk tamamen satın alınmış mı?
            if not koltuk.koltuk_durumu:
                redis_client.delete(kilit_anahtari)  # Boşuna 10 dk kilitli kalmasın diye kilidi temizliyoruz
                return Response({'hata': 'Bu koltuk zaten satılmış.'}, status=status.HTTP_400_BAD_REQUEST)

            # Veritabanında koltuk_durumu'nu bilerek False YAPMIYORUZ.
            # Sadece rezervasyon (sepet) kaydını oluşturuyoruz.
            Rezervasyon.objects.create(
                user=request.user,
                koltuk=koltuk,
                rezervasyon_durumu='beklemede'
            )

            return Response(
                {'basari': f'{koltuk.koltuk_no} numaralı koltuk 10 dakikalığına size rezerve edildi.'},
                status=status.HTTP_201_CREATED
            )

    except Koltuk.DoesNotExist:
        # Olmayan bir koltuk ID'si geldiyse aldığımız Redis kilidini siliyoruz
        redis_client.delete(kilit_anahtari)
        return Response({'hata': 'Böyle bir koltuk bulunamadı.'}, status=status.HTTP_404_NOT_FOUND)
    except Exception:
        # Beklenmedik herhangi bir veritabanı hatasında kilidi serbest bırakıp hatayı yükseltiyoruz
        redis_client.delete(kilit_anahtari)
        raise


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def satin_al(request, koltuk_id):
    kilit_anahtari = f"koltuk_kilit_{koltuk_id}"

    # 1. ADIM: Ön Redis Süre ve Sahiplik Kontrolü (Veritabanını gereksiz kilitlemeden hızlı reddetmek için)
    kilit_sahibi = redis_client.get(kilit_anahtari)

    # Redis'te anahtar yoksa ya hiç rezerve edilmemiştir ya da 10 dakikalık süre dolmuştur.
    if not kilit_sahibi:
        return Response(
            {'hata': 'Aktif rezervasyonunuz bulunamadı veya 10 dakikalık süreniz doldu.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    # Kilidi tutan kullanıcı ID'si, şu an istek atan kullanıcıyla (request.user.id) aynı mı?
    if str(kilit_sahibi) != str(request.user.id):
        return Response(
            {'hata': 'Bu koltuk başka bir kullanıcı tarafından rezerve edilmiş.'},
            status=status.HTTP_403_FORBIDDEN
        )

    # 2. ADIM: Veritabanı İşlemi
    with transaction.atomic():
        try:
            # Yine pessimistic lock atıyoruz ki biz güncellerken başkası araya girmesin
            koltuk = Koltuk.objects.select_for_update().get(id=koltuk_id)

            # Satır kilidi alındıktan sonra Redis kilidini tekrar doğruluyoruz;
            # ilk kontrol ile veritabanı kilidi arasındaki milisaniyelerde 10 dakikalık süre dolmuş olabilir.
            guncel_kilit_sahibi = redis_client.get(kilit_anahtari)
            if not guncel_kilit_sahibi:
                return Response(
                    {'hata': 'İşlem sırasında 10 dakikalık rezervasyon süreniz doldu.'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if str(guncel_kilit_sahibi) != str(request.user.id):
                return Response(
                    {'hata': 'Bu koltuk başka bir kullanıcı tarafından rezerve edilmiş.'},
                    status=status.HTTP_403_FORBIDDEN
                )

            # Eğer koltuk zaten daha önceden satılmışsa (durumu False ise) işlemi iptal et
            if not koltuk.koltuk_durumu:
                redis_client.delete(kilit_anahtari)
                return Response({'hata': 'Bu koltuk zaten satın alınmış.'}, status=status.HTTP_400_BAD_REQUEST)

            # Sepette bekleyen rezervasyon kaydını SADECE isteği atan kullanıcı (user=request.user) için bul
            rezervasyon = Rezervasyon.objects.filter(
                user=request.user,
                koltuk=koltuk,
                rezervasyon_durumu='beklemede'
            ).last()

            if not rezervasyon:
                return Response(
                    {'hata': 'Size ait bekleyen bir rezervasyon kaydı bulunamadı.'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 1. Adım: Koltuğu kalıcı olarak doluya çek
            koltuk.koltuk_durumu = False
            koltuk.save()

            # 2. Adım: Rezervasyonun durumunu 'onaylandi' yap
            rezervasyon.rezervasyon_durumu = 'onaylandi'
            rezervasyon.save()

           # 3. Adım: Veritabanı işlemi gerçekten onaylandığında (commit) Redis kilidini sil
            transaction.on_commit(lambda: redis_client.delete(kilit_anahtari))
            
            return Response(
                {'basari': f'{koltuk.koltuk_no} numaralı koltuk için rezervasyonunuz onaylandı ve biletiniz oluşturuldu.'},
                status=status.HTTP_200_OK
            )

        except Koltuk.DoesNotExist:
            return Response({'hata': 'Böyle bir koltuk bulunamadı.'}, status=status.HTTP_404_NOT_FOUND)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def biletlerim(request):
    # 10 dakikası (600 saniye) dolmuş ama hala 'beklemede' görünen kayıtları 'iptal' durumuna çekiyoruz
    Rezervasyon.objects.filter(
        user=request.user,
        rezervasyon_durumu='beklemede',
        olusturulma_tarihi__lt=timezone.now() - timedelta(seconds=600)
    ).update(rezervasyon_durumu='iptal')

    # select_related('koltuk') ile her rezervasyon için koltuk tablosuna ayrı sorgu atılmasını (N+1) önlüyoruz
    rezervasyonlar = Rezervasyon.objects.filter(user=request.user).select_related('koltuk')

    bilet_listesi = []
    for rez in rezervasyonlar:
        bilet_listesi.append({
            'rezervasyon_id': rez.id,
            'koltuk_no': rez.koltuk.koltuk_no,
            'durum': rez.rezervasyon_durumu
        })

    return Response({'biletlerim': bilet_listesi}, status=status.HTTP_200_OK)
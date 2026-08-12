# 12A — Shadow Score Contract Fixes

Bu ek paket Aşama 12'yi kapatmak için dört sözleşme düzeltmesini uygular:

1. TIME_MISMATCH zaman hizalamasını başarısız yapar.
2. Legacy ile ortak derived risk boolean'larını shadow risk skoruna bağlar.
3. Shadow dönüşümlerini versioned constant altında toplar.
4. Feature usage ve component-weight score setlerini eksiksiz doğrular.

Yeni karar kuralı eklenmemiştir. Legacy skor ve lifecycle kararları değişmemiştir.

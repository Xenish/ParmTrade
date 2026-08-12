# 14A — Market Phase Transition Reachability Fix

## Düzeltilen geçişler

```text
EXHAUSTION -> DECAY
ACCEPTANCE -> EXPANSION
```

## Exhaustion recovery

`exhaustion_supported`, derived risk sayısı ile weakening kanıtlarından hesaplanır. `EXHAUSTION` phase'i için:

```text
structural failure -> FAILED
exhaustion supported -> EXHAUSTION
pressure cooled -> DECAY
```

Recovery geçişi iki COMPLETE doğrulama ister.

## Re-expansion

Acceptance'tan expansion'a dönüş için:

```text
holding = true
derived risk = none
strengthening evidence >= 2
absolute expansion evidence >= 3
```

Yalnız absolute yüksek değerler yeterli değildir; önceki COMPLETE snapshot'a göre yeniden ivmelenme gerekir.

## Güvenlik

- Phase çıkarımı legacy veya shadow score kullanmaz.
- PARTIAL state değiştirmez.
- Legacy signal event'leri phase değişiminden etkilenmez.
- Bütün transition edge'leri inference katmanından erişilebilirlik testiyle korunur.

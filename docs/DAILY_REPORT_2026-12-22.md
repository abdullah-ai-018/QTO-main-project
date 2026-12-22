# Daily Report: 22 December 2026

**Project:** CONTRACTORLIST PRO, flooring trade

## 1. Subah se, commit aur push ho chuka (branch `abdullah`)

- Flooring ka plan aur trade developer guide likhi.
- Project banate waqt trade chunne ka option: sirf chune hue trades dikhte hain.
- Flooring ki plan screen drywall jaisi banayi, usi theme aur tools ke saath (17 condition types).
- Flooring downloads mein waste aur total columns.

## 2. Aaj ka baaki kaam (commit aur push ho chuka)

**Flooring ke 8 steps**
- Finish plan aur schedule wale pages khud dhoondna.
- Scale verify kiye baghair koi measurement nahi.
- Kamre, unke number aur naam pehchanna.
- Finish schedule, legend, room tags aur kamre ke andar likhe material codes padhna.
- Har kamre ko floor, wall base aur wall finish se milana; shak wali cheez par flag.
- **Run Takeoff** button aur "Rooms to check" list: aap ke accept karne se pehle kuch add nahi hota.

**Rules**
- Har material ka waste aur attic stock (estimator se confirm karna baaki).
- Locker room restroom se alag.
- Restroom mein wall base sirf tab, jab drawing mein di gayi ho.
- Darwaze ki choraai wall base aur wall tile se ghatti hai.

**Verification**
- Alag agents ne backend, screen aur asli plans check kiye.
- Un ke pakde hue masle theek kiye, jaise proposed outline ka delete ho sakna, dobara Add par duplicate aur scale badalne par ghalat door deduction.

## 3. Naye plans par testing

| Plan | Nateeja |
|---|---|
| WF Sunnyside | 19 room tags padhe gaye; outlines 3 se barh kar 18 |
| Austin Childcare | Scanned PDF, auto takeoff nahi chalta |
| Loft Works | Scanned PDF, auto takeoff nahi chalta |
| Flooring qween (84-14 Queens Blvd) | Finish schedule nahi, finishes default rules se |

## 4. Jo abhi theek nahi

- Sunnyside: lobby aur vestibule aik outline bante hain, haath se banane parenge.
- Glass sliding door wale offices mein darwaza nahi ghatta, is liye base LF zyada aata hai.
- Office #1 aur #2 ka area takreeban 11 SF zyada.
- Apartment aur retail plans mein kai kamre jur jate hain.
- Screen browser mein abhi nahi dekhi gayi.
- Scanned ya picture wale schedule ki AI reading asli model par test nahi hui.

## 5. Halat

- Poora test suite pass, backend aur worker rebuild ho chuke.
- Drywall aur roofing ke code folders mein aaj ke uncommitted kaam se koi tabdeeli nahi.

## 6. Agla qadam

1. Sunnyside ko screen par test karna.
2. Estimator se waste, attic stock aur restroom rule confirm karwana.
3. Test mein jo masle niklein unhein theek karna.
4. Glass door deduction aur open-area (lobby) detection behtar karna.

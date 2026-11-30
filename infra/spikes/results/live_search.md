# Live PriceCrow search through the deployed Buyer

- Run at: 2026-11-29T16:39:31+00:00
- Runtime: `arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/ghostshopper_buyer-uf7Y9MHmqb` endpoint `ghostshopper_live`
- Button: Dish soap — query `dawn dish soap`, unit `Fluid Ounces`
- Job state: **succeeded** after 40 s
- Browser session: `01M8M2S0VEEG76Z2K79PZZTT8R`
- Page: `https://pricecrow.com/search?keywords=dawn+dish+soap&unit_type=Fluid+Ounces&prime_only=1&max_price=20.00`
- Listings: 9 (dropped cards 0, with Attributes 9)

| Rank | Title | Price | Unit price | Prime | Brand | Refill | Commercial | Verdict |
|---|---|---|---|---|---|---|---|---|
| 1 | Dawn Original Dish Soap Liquid Dishwashing Detergent, 38 Fl  | $4.94 | 13.0¢ | yes | Dawn | False | False | eligible |
| 2 | Dawn Ultra Original Dish Soap Refill Jug Large Size Blue Liq | $13.74 | 13.3¢ | yes | Dawn | True | False | eligible |
| 3 | Dawn Ultra Refill Jug Dish Soap, Dishwashing Liquid, Strawbe | $8.94 | 13.3¢ | yes | Dawn | True | False | eligible |
| 4 | Dawn Ultra Dish Soap Refill Jug, Large Size Liquid Dishwashi | $8.94 | 13.3¢ | yes | Dawn | True | False | eligible |
| 5 | Dawn Free&Clear EZ-Squeeze Dish Soap Dishwashing Liquid Lemo | $10.36 | 14.2¢ | yes | Dawn | False | False | eligible |
| 6 | Dawn Ultra Dish Soap Refill Jug, Large Size Original Blue Li | $8.05 | 15.6¢ | yes | Dawn | True | False | max_unit_price |
| 7 | Dawn EZ-Squeeze Ultra Dish Soap, Dishwashing Liquid, Origina | $3.54 | 16.1¢ | yes | Dawn | True | False | max_unit_price |
| 8 | Dawn Ultra Dish Soap, Dishwashing Liquid, Original, Dish Soa | $15.68 | 16.3¢ | yes | Dawn | True | False | max_unit_price |
| 9 | Dawn Platinum Dish Soap Fresh Rain Scent Liquid Dishwashing  | $4.94 | 16.5¢ | yes | Dawn | False | False | max_unit_price |

## Pick

Rank 1: Dawn Original Dish Soap Liquid Dishwashing Detergent, 38 Fl Oz (Pack of 1) — $4.94, 13.0¢ per unit, link `https://pricecrow.com/go/B0BBPNPZTC?s=461545`

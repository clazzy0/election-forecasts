# Election forecasts

Two live models that forecast elections while the votes were still being counted: Brazil's presidential runoff (October 25, 2026) and New Zealand's general election (November 7, 2026).

Early results can mislead, because some places count faster than others. Both models compare each place with how it voted before, then project the votes still to come.

| | Brazil | New Zealand |
|---|---|---|
| Model | Vote swing | Monte Carlo simulation with Kalman updates |
| Live data | 5,571 municipalities | 2,600+ polling stations in 71 electorates |
| Accuracy | Within 0.4 points of the final result, from 5% counted | Within one seat for both major parties, from 20% counted |
| Against Polymarket | 51.6% of the vote for Lula while the market gave a 61% chance of winning | 83% chance for the prime minister while the market said 55% |

## New Zealand: model against market

![The model's chance that Luxon stays prime minister, Polymarket's price, and the gap between them](new-zealand/chart.png)

At 3:52 AM New York time the model gave Christopher Luxon an 83% chance of staying prime minister, and Polymarket's price was 55%: a 28-point edge. By 4:18 AM the price was 86%.

## Brazil: model against raw count and market

![Lula's share of the vote in the raw count and in the model, above Polymarket's price of a Lula win](brazil/chart.png)

The raw count had Lula behind from about 15% to 48% counted. The model had Lula ahead all night, and Lula won with 51.77%. This model forecasts a share of the vote, not a chance of winning, so its edge over the market can't be measured in points.

## How it was made

**Brazil.** Each run pulled the electoral court's results for every municipality and compared them with the first round. The change, blended across the municipality, its state and the country, was applied to the votes still to come.

**New Zealand.** Polls fed a simulation of all 71 electorates and the seat count. During the count, each polling station was compared with its 2023 result, and Kalman updates moved the simulations toward the real votes. The prime minister odds also include fixed judgments about which parties would govern together.

**Built with** Python's standard library, plus matplotlib for the charts. **Data:** Brazil's Tribunal Superior Eleitoral, New Zealand's Electoral Commission, and Polymarket prices.

## Run it

```
python3 brazil/replay.py       # rerun the Brazil model on the saved vote counts
python3 new-zealand/edge.py    # compare the New Zealand model with the market
```

29 of the 32 Brazil runs reproduce exactly. The first three, before 2% counted, used earlier code. The New Zealand code is here to read: its raw feed is too large to include, so the log of every forecast is included instead.

## What to know

- New Zealand's model was far too sure of one thing. It gave the governing bloc a 99.97% chance of a majority on election night. After special votes, the bloc finished one seat short.
- It was also edited several times during the count, so its log is not from one fixed version.
- The 28-point gap was one of the widest of the night. With one check an hour, the price moved toward the model in 13 of 20 overlapping checks. One night can't prove a lasting edge.
- No New Zealand government had been agreed as of December 24, 2026, so the prime minister forecast was still open.

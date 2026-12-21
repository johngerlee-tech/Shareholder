import Foundation

/// 離線預覽／無後端連線時的內建台股範例資料，確保 Xcode Preview 與 Simulator 可即時完整體驗
enum MockDataProvider {
    static let marketOverview = MarketOverview(
        tradeDate: "2026-12-18",
        tdccDataDate: "2026-12-18",
        taiexClose: 23482.65,
        taiexChange: 198.42,
        taiexChangePct: 0.85,
        taiexVolumeBillion: 4186.5,
        tpexClose: 264.18,
        tpexChange: 2.36,
        tpexChangePct: 0.90,
        tpexVolumeBillion: 1042.8,
        advancingCount: 1086,
        decliningCount: 612,
        unchangedCount: 142,
        foreignNetBillion: 184.6,
        trustNetBillion: 42.8,
        dealerNetBillion: 16.2,
        marginBalanceBillion: 3284.5,
        marginChangeBillion: 18.4,
        shortBalanceLots: 296420,
        shortChangeLots: 4280,
        txForeignOiNet: -31420,
        txForeignOiChange: 2680,
        mtxRetailRatioPct: -8.45
    )

    static let stocks: [StockSummary] = [
        StockSummary(
            stockId: "2330", name: "台積電", market: "TWSE", industry: "半導體",
            capitalBillion: 2593.0, isAttention: false, isDisposition: false,
            price: 1085.0, change: 15.0, changePct: 1.40, volume: 38420,
            sparkline: [1015, 1022, 1018, 1030, 1042, 1038, 1055, 1060, 1070, 1085],
            chipSummary: ChipSummary(
                dataDate: "2026-12-18", majorThresholdLots: 1000, minorThresholdLots: 10,
                majorRatioPct: 88.24, majorRatioWow: 0.42, majorHolders: 1542, majorHoldersWow: 14,
                minorRatioPct: 4.92, minorRatioWow: -0.28, minorHolders: 1184200, minorHoldersWow: -8420,
                consecutiveMajorUpWeeks: 4, consecutiveMinorDownWeeks: 4
            ),
            fundamental: Fundamental(
                period: "2026Q3", monthlyRevenueMillion: 298420, revenueYoyPct: 31.8,
                grossMarginPct: 57.8, operatingMarginPct: 47.2, netMarginPct: 42.6,
                roePct: 28.4, roaPct: 18.9, eps: 12.54, peRatio: 21.4,
                insiderHoldingPct: 6.2, insiderChangePct: 0.05
            )
        ),
        StockSummary(
            stockId: "2317", name: "鴻海", market: "TWSE", industry: "其他電子",
            capitalBillion: 1386.0, isAttention: false, isDisposition: false,
            price: 214.5, change: 3.5, changePct: 1.66, volume: 64210,
            sparkline: [196, 198, 201, 200, 204, 207, 206, 209, 211, 214.5],
            chipSummary: ChipSummary(
                dataDate: "2026-12-18", majorThresholdLots: 1000, minorThresholdLots: 10,
                majorRatioPct: 76.50, majorRatioWow: 0.31, majorHolders: 982, majorHoldersWow: 8,
                minorRatioPct: 8.85, minorRatioWow: -0.22, minorHolders: 842100, minorHoldersWow: -5120,
                consecutiveMajorUpWeeks: 3, consecutiveMinorDownWeeks: 3
            ),
            fundamental: Fundamental(
                period: "2026Q3", monthlyRevenueMillion: 682500, revenueYoyPct: 19.4,
                grossMarginPct: 6.4, operatingMarginPct: 3.1, netMarginPct: 2.6,
                roePct: 11.8, roaPct: 4.5, eps: 3.55, peRatio: 16.2,
                insiderHoldingPct: 12.4, insiderChangePct: 0.0
            )
        ),
        StockSummary(
            stockId: "2454", name: "聯發科", market: "TWSE", industry: "半導體",
            capitalBillion: 160.0, isAttention: false, isDisposition: false,
            price: 1340.0, change: 20.0, changePct: 1.52, volume: 7850,
            sparkline: [1260, 1275, 1265, 1285, 1295, 1300, 1315, 1310, 1320, 1340],
            chipSummary: ChipSummary(
                dataDate: "2026-12-18", majorThresholdLots: 1000, minorThresholdLots: 10,
                majorRatioPct: 79.40, majorRatioWow: 0.28, majorHolders: 326, majorHoldersWow: 5,
                minorRatioPct: 7.45, minorRatioWow: -0.19, minorHolders: 215400, minorHoldersWow: -1820,
                consecutiveMajorUpWeeks: 3, consecutiveMinorDownWeeks: 2
            ),
            fundamental: Fundamental(
                period: "2026Q3", monthlyRevenueMillion: 51200, revenueYoyPct: 22.1,
                grossMarginPct: 48.9, operatingMarginPct: 21.6, netMarginPct: 19.4,
                roePct: 24.5, roaPct: 15.2, eps: 16.2, peRatio: 20.1,
                insiderHoldingPct: 8.9, insiderChangePct: 0.12
            )
        ),
        StockSummary(
            stockId: "3017", name: "奇鋐", market: "TWSE", industry: "電腦週邊",
            capitalBillion: 38.8, isAttention: true, isDisposition: false,
            price: 692.0, change: 24.0, changePct: 3.59, volume: 12480,
            sparkline: [610, 618, 625, 640, 635, 650, 662, 670, 668, 692],
            chipSummary: ChipSummary(
                dataDate: "2026-12-18", majorThresholdLots: 1000, minorThresholdLots: 10,
                majorRatioPct: 69.50, majorRatioWow: 0.64, majorHolders: 118, majorHoldersWow: 4,
                minorRatioPct: 10.20, minorRatioWow: -0.45, minorHolders: 48200, minorHoldersWow: -1450,
                consecutiveMajorUpWeeks: 5, consecutiveMinorDownWeeks: 4
            ),
            fundamental: Fundamental(
                period: "2026Q3", monthlyRevenueMillion: 7420, revenueYoyPct: 42.6,
                grossMarginPct: 24.1, operatingMarginPct: 15.8, netMarginPct: 12.6,
                roePct: 31.2, roaPct: 16.8, eps: 6.42, peRatio: 24.5,
                insiderHoldingPct: 19.2, insiderChangePct: 0.15
            )
        ),
        StockSummary(
            stockId: "8069", name: "元太", market: "TPEx", industry: "光電業",
            capitalBillion: 114.6, isAttention: false, isDisposition: false,
            price: 294.5, change: 6.5, changePct: 2.26, volume: 9640,
            sparkline: [272, 275, 278, 276, 281, 284, 286, 289, 288, 294.5],
            chipSummary: ChipSummary(
                dataDate: "2026-12-18", majorThresholdLots: 1000, minorThresholdLots: 10,
                majorRatioPct: 72.40, majorRatioWow: 0.48, majorHolders: 214, majorHoldersWow: 6,
                minorRatioPct: 9.10, minorRatioWow: -0.31, minorHolders: 74600, minorHoldersWow: -980,
                consecutiveMajorUpWeeks: 4, consecutiveMinorDownWeeks: 3
            ),
            fundamental: Fundamental(
                period: "2026Q3", monthlyRevenueMillion: 3180, revenueYoyPct: 27.4,
                grossMarginPct: 52.3, operatingMarginPct: 29.4, netMarginPct: 26.8,
                roePct: 21.8, roaPct: 14.1, eps: 2.35, peRatio: 25.2,
                insiderHoldingPct: 18.6, insiderChangePct: 0.08
            )
        ),
        StockSummary(
            stockId: "3529", name: "力旺", market: "TPEx", industry: "半導體",
            capitalBillion: 7.5, isAttention: true, isDisposition: true,
            price: 3180.0, change: 55.0, changePct: 1.76, volume: 820,
            sparkline: [2980, 3010, 3040, 3020, 3075, 3100, 3090, 3120, 3125, 3180],
            chipSummary: ChipSummary(
                dataDate: "2026-12-18", majorThresholdLots: 1000, minorThresholdLots: 10,
                majorRatioPct: 70.80, majorRatioWow: 0.35, majorHolders: 38, majorHoldersWow: 2,
                minorRatioPct: 9.80, minorRatioWow: -0.25, minorHolders: 18200, minorHoldersWow: -320,
                consecutiveMajorUpWeeks: 3, consecutiveMinorDownWeeks: 3
            ),
            fundamental: Fundamental(
                period: "2026Q3", monthlyRevenueMillion: 420, revenueYoyPct: 24.5,
                grossMarginPct: 100.0, operatingMarginPct: 56.4, netMarginPct: 48.2,
                roePct: 46.2, roaPct: 38.5, eps: 7.12, peRatio: 62.0,
                insiderHoldingPct: 17.4, insiderChangePct: 0.0
            )
        )
    ]

    static func mockRankings(market: MarketScope, dimension: RankingDimension, periodDays: Int) -> RankingResponse {
        let filtered = stocks.filter { market == .all || $0.market == market.rawValue }
        let items = filtered.enumerated().map { idx, s in
            let primary: (String, Double, String)
            let secondary: (String, Double, String)
            switch dimension {
            case .tdccMajor:
                let wow = s.chipSummary?.majorRatioWow ?? 0
                let ratio = s.chipSummary?.majorRatioPct ?? 0
                primary = ("1000張週增減", wow, String(format: "%+.2f%%", wow))
                secondary = ("大戶持股", ratio, String(format: "%.2f%%", ratio))
            case .institutional, .foreignNet, .trustNet:
                let net = Double((filtered.count - idx) * 2450 * periodDays / 5)
                primary = ("\(dimension.title)\(periodDays)日", net, String(format: "%+.0f張", net))
                secondary = ("外資淨買賣", net * 0.72, String(format: "%+.0f張", net * 0.72))
            case .momentum, .volumeSurge:
                let turnover = s.price * Double(s.volume) / 100000.0
                primary = ("成交金額", turnover, String(format: "%.1f億", turnover))
                secondary = ("當沖比率", 34.5, "34.5%")
            default:
                let badge = s.isDisposition ? "處置股" : (s.isAttention ? "注意股" : "高當沖")
                primary = (dimension.title, s.isDisposition ? 100 : 50, badge)
                secondary = ("當沖率", 42.8, "42.8%")
            }
            return RankingItem(
                rank: idx + 1, stockId: s.stockId, name: s.name, market: s.market,
                price: s.price, change: s.change, changePct: s.changePct, volume: s.volume,
                isAttention: s.isAttention, isDisposition: s.isDisposition,
                primaryLabel: primary.0, primaryValue: primary.1, primaryDisplay: primary.2,
                secondaryLabel: secondary.0, secondaryValue: secondary.1, secondaryDisplay: secondary.2,
                targetTab: dimension == .momentum ? "technical" : "chips"
            )
        }
        return RankingResponse(
            market: market.rawValue,
            dimension: dimension.rawValue,
            periodDays: periodDays,
            dataDate: "2026-12-18",
            dateLabel: dimension == .tdccMajor ? "集保週更基準日：2026-12-18" : "盤後日更基準日：2026-12-18",
            totalCount: items.count,
            items: items
        )
    }

    static func mockAlignedChart(stockId: String, majorLots: Int) -> AlignedChartResponse {
        let base = stocks.first(where: { $0.stockId == stockId })?.price ?? 500.0
        let baseMajor = stocks.first(where: { $0.stockId == stockId })?.chipSummary?.majorRatioPct ?? 72.0
        var points: [AlignedChartPoint] = []
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd"
        let cal = Calendar.current
        let anchor = formatter.date(from: "2026-12-18") ?? Date()

        for i in 0..<30 {
            let offset = 29 - i
            let d = cal.date(byAdding: .day, value: -offset, to: anchor) ?? anchor
            let dStr = formatter.string(from: d)
            let progress = Double(i) / 29.0
            let wave = sin(Double(i) * 0.45) * base * 0.015
            let close = (base * (0.93 + 0.07 * progress) + wave)
            let open = close * (1.0 - (i % 3 == 0 ? 0.008 : -0.006))
            let high = max(open, close) * 1.012
            let low = min(open, close) * 0.988
            let major = baseMajor - 1.6 + 1.6 * progress
            points.append(
                AlignedChartPoint(
                    tradeDate: dStr,
                    open: (open * 100).rounded() / 100,
                    high: (high * 100).rounded() / 100,
                    low: (low * 100).rounded() / 100,
                    close: (close * 100).rounded() / 100,
                    volume: 12000 + (i % 5) * 3200,
                    ma5: i >= 4 ? close * 0.994 : nil,
                    ma20: i >= 19 ? close * 0.978 : nil,
                    tdccDate: dStr,
                    majorRatioPct: (major * 100).rounded() / 100,
                    minorRatioPct: ((100 - major) * 0.14 * 100).rounded() / 100,
                    foreignNet: (i % 4 == 0 ? -1200 : 2850),
                    trustNet: 640,
                    dealerNet: 180
                )
            )
        }
        return AlignedChartResponse(
            stockId: stockId,
            majorThresholdLots: majorLots,
            minorThresholdLots: 10,
            latestTradeDate: "2026-12-18",
            latestTdccDate: "2026-12-18",
            keyLevels: SupportResistance(
                supportPrice: (base * 0.94).rounded(),
                resistancePrice: (base * 1.04).rounded(),
                pivotPrice: base
            ),
            points: points
        )
    }

    static let presets: [StrategyPreset] = [
        StrategyPreset(
            id: "thousand_lot_core",
            name: "千張大戶＋內部人穩定＋外投同買",
            subtitle: "核心多因子複合模型",
            description: "千張大戶週增持、董監持股穩定且外資與投信近 5 日合計買超。",
            isVipOnly: false,
            tags: ["千張大戶", "董監穩定", "外投連買"],
            matchCount: 5
        ),
        StrategyPreset(
            id: "major_buy_minor_sell",
            name: "大戶連買＋散戶連賣",
            subtitle: "籌碼集中度翻多模型",
            description: "400 張以上大股東連週加碼，同時 10 張以下小股東持股比例下降。",
            isVipOnly: false,
            tags: ["大戶連買", "散戶退場", "籌碼集中"],
            matchCount: 6
        ),
        StrategyPreset(
            id: "main_force_margin",
            name: "主力融資同步推進策略",
            subtitle: "波段攻擊動能篩選（VIP）",
            description: "大戶持股增溫、三大法人 5 日買超且融資餘額順勢增加。",
            isVipOnly: true,
            tags: ["VIP進階", "主力融資", "波段攻擊"],
            matchCount: 4
        ),
        StrategyPreset(
            id: "foreign_trust_combo",
            name: "外資投信連 3 日同買焦點",
            subtitle: "土洋法人共識策略（VIP）",
            description: "外資與投信連續至少 3 個交易日同步站在買方，且千張大戶佔比穩定上升。",
            isVipOnly: true,
            tags: ["VIP進階", "土洋同買", "法人共識"],
            matchCount: 4
        )
    ]

    static func mockDetail(stockId: String) -> StockDetailResponse {
        let s = stocks.first(where: { $0.stockId == stockId }) ?? stocks[0]
        return StockDetailResponse(
            stock: s,
            keyLevels: SupportResistance(
                supportPrice: (s.price * 0.94).rounded(),
                resistancePrice: (s.price * 1.05).rounded(),
                pivotPrice: s.price
            ),
            latestInstitutional: DailyInstitutional(
                tradeDate: "2026-12-18",
                foreignNet: 8420,
                trustNet: 1680,
                dealerNet: 410,
                totalInstNet: 10510,
                marginBalance: 24820,
                marginChange: 340,
                shortBalance: 1620,
                shortChange: 85
            ),
            topBuyBrokers: [
                BrokerBranch(brokerCode: "8440", brokerName: "摩根大通", buyLots: 3820, sellLots: 620, netLots: 3200, avgPrice: s.price * 0.996, isTracked: true),
                BrokerBranch(brokerCode: "9268", brokerName: "凱基-台北", buyLots: 2650, sellLots: 910, netLots: 1740, avgPrice: s.price * 0.998, isTracked: true),
                BrokerBranch(brokerCode: "1440", brokerName: "美林", buyLots: 1840, sellLots: 420, netLots: 1420, avgPrice: s.price * 0.995, isTracked: false)
            ],
            topSellBrokers: [
                BrokerBranch(brokerCode: "9600", brokerName: "富邦建國", buyLots: 320, sellLots: 1940, netLots: -1620, avgPrice: s.price * 1.002, isTracked: false),
                BrokerBranch(brokerCode: "9100", brokerName: "群益金鼎", buyLots: 210, sellLots: 1320, netLots: -1110, avgPrice: s.price * 1.001, isTracked: false)
            ],
            news: [
                StockNews(
                    id: 1,
                    title: "\(s.name)(\(s.stockId))法說釋出正向展望，千張大戶連週增持引市場關注",
                    source: "鉅亨網",
                    publishedAt: "2026-12-18T16:20:00",
                    url: "https://news.example.com",
                    sentiment: "bullish",
                    summary: "\(s.name) 單月營收動能穩健，外資與投信近五日籌碼同步轉趨積極。"
                )
            ]
        )
    }
}

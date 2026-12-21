import Foundation

struct ChipSummary: Codable, Hashable {
    let dataDate: String
    let majorThresholdLots: Int
    let minorThresholdLots: Int
    let majorRatioPct: Double
    let majorRatioWow: Double
    let majorHolders: Int
    let majorHoldersWow: Int
    let minorRatioPct: Double
    let minorRatioWow: Double
    let minorHolders: Int
    let minorHoldersWow: Int
    let consecutiveMajorUpWeeks: Int
    let consecutiveMinorDownWeeks: Int

    enum CodingKeys: String, CodingKey {
        case dataDate = "data_date"
        case majorThresholdLots = "major_threshold_lots"
        case minorThresholdLots = "minor_threshold_lots"
        case majorRatioPct = "major_ratio_pct"
        case majorRatioWow = "major_ratio_wow"
        case majorHolders = "major_holders"
        case majorHoldersWow = "major_holders_wow"
        case minorRatioPct = "minor_ratio_pct"
        case minorRatioWow = "minor_ratio_wow"
        case minorHolders = "minor_holders"
        case minorHoldersWow = "minor_holders_wow"
        case consecutiveMajorUpWeeks = "consecutive_major_up_weeks"
        case consecutiveMinorDownWeeks = "consecutive_minor_down_weeks"
    }
}

struct TDCCLevel: Codable, Identifiable, Hashable {
    var id: Int { level }
    let level: Int
    let label: String
    let holders: Int
    let shares: Int
    let ratioPct: Double
    let isMajor: Bool
    let isMinor: Bool

    enum CodingKeys: String, CodingKey {
        case level, label, holders, shares
        case ratioPct = "ratio_pct"
        case isMajor = "is_major"
        case isMinor = "is_minor"
    }
}

struct WeeklyChipHistoryPoint: Codable, Identifiable, Hashable {
    var id: String { dataDate }
    let dataDate: String
    let majorRatioPct: Double
    let majorHolders: Int
    let minorRatioPct: Double
    let minorHolders: Int
    let totalHolders: Int

    enum CodingKeys: String, CodingKey {
        case dataDate = "data_date"
        case majorRatioPct = "major_ratio_pct"
        case majorHolders = "major_holders"
        case minorRatioPct = "minor_ratio_pct"
        case minorHolders = "minor_holders"
        case totalHolders = "total_holders"
    }
}

struct StockChipDetail: Codable {
    let stockId: String
    let majorThresholdLots: Int
    let minorThresholdLots: Int
    let summary: ChipSummary?
    let levels: [TDCCLevel]
    let history: [WeeklyChipHistoryPoint]

    enum CodingKeys: String, CodingKey {
        case stockId = "stock_id"
        case majorThresholdLots = "major_threshold_lots"
        case minorThresholdLots = "minor_threshold_lots"
        case summary, levels, history
    }
}

struct AlignedChartPoint: Codable, Identifiable, Hashable {
    var id: String { tradeDate }
    let tradeDate: String
    let open: Double
    let high: Double
    let low: Double
    let close: Double
    let volume: Int
    let ma5: Double?
    let ma20: Double?
    let tdccDate: String?
    let majorRatioPct: Double?
    let minorRatioPct: Double?
    let foreignNet: Int
    let trustNet: Int
    let dealerNet: Int

    enum CodingKeys: String, CodingKey {
        case tradeDate = "trade_date"
        case open, high, low, close, volume, ma5, ma20
        case tdccDate = "tdcc_date"
        case majorRatioPct = "major_ratio_pct"
        case minorRatioPct = "minor_ratio_pct"
        case foreignNet = "foreign_net"
        case trustNet = "trust_net"
        case dealerNet = "dealer_net"
    }

    var parsedDate: Date {
        Self.isoFormatter.date(from: tradeDate) ?? Date()
    }

    private static let isoFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        return f
    }()
}

struct AlignedChartResponse: Codable {
    let stockId: String
    let majorThresholdLots: Int
    let minorThresholdLots: Int
    let latestTradeDate: String?
    let latestTdccDate: String?
    let keyLevels: SupportResistance?
    let points: [AlignedChartPoint]

    enum CodingKeys: String, CodingKey {
        case stockId = "stock_id"
        case majorThresholdLots = "major_threshold_lots"
        case minorThresholdLots = "minor_threshold_lots"
        case latestTradeDate = "latest_trade_date"
        case latestTdccDate = "latest_tdcc_date"
        case keyLevels = "key_levels"
        case points
    }
}

struct DailyInstitutional: Codable, Identifiable, Hashable {
    var id: String { tradeDate }
    let tradeDate: String
    let foreignNet: Int
    let trustNet: Int
    let dealerNet: Int
    let totalInstNet: Int
    let marginBalance: Int
    let marginChange: Int
    let shortBalance: Int
    let shortChange: Int

    enum CodingKeys: String, CodingKey {
        case tradeDate = "trade_date"
        case foreignNet = "foreign_net"
        case trustNet = "trust_net"
        case dealerNet = "dealer_net"
        case totalInstNet = "total_inst_net"
        case marginBalance = "margin_balance"
        case marginChange = "margin_change"
        case shortBalance = "short_balance"
        case shortChange = "short_change"
    }
}

struct BrokerBranch: Codable, Identifiable, Hashable {
    var id: String { brokerCode }
    let brokerCode: String
    let brokerName: String
    let buyLots: Int
    let sellLots: Int
    let netLots: Int
    let avgPrice: Double
    let isTracked: Bool

    enum CodingKeys: String, CodingKey {
        case brokerCode = "broker_code"
        case brokerName = "broker_name"
        case buyLots = "buy_lots"
        case sellLots = "sell_lots"
        case netLots = "net_lots"
        case avgPrice = "avg_price"
        case isTracked = "is_tracked"
    }
}

// MARK: - Phase 1~3 擴充模型（多週期 K 線、財經媒體新聞、營收／獲利／股利雙軸）

struct KLineBar: Codable, Identifiable, Hashable {
    var id: String { time }
    let time: String
    let open: Double
    let high: Double
    let low: Double
    let close: Double
    let volume: Int
    let change: Double
    let changePct: Double
    let ma5: Double?
    let ma10: Double?
    let ma20: Double?
    let ma60: Double?
    let k: Double?
    let d: Double?
    let dif: Double?
    let macd: Double?
    let osc: Double?

    enum CodingKeys: String, CodingKey {
        case time, open, high, low, close, volume, change
        case changePct = "change_pct"
        case ma5, ma10, ma20, ma60, k, d, dif, macd, osc
    }
}

struct KLineResponse: Codable {
    let stockId: String
    let interval: String
    let adjusted: Bool
    let source: String
    let count: Int
    let bars: [KLineBar]

    enum CodingKeys: String, CodingKey {
        case stockId = "stock_id"
        case interval, adjusted, source, count, bars
    }
}

struct MediaNewsItem: Codable, Identifiable, Hashable {
    let id: String
    let title: String
    let source: String
    let publishedAt: String
    let url: String
    let category: String
    let sentiment: String
    let summary: String

    enum CodingKeys: String, CodingKey {
        case id, title, source
        case publishedAt = "published_at"
        case url, category, sentiment, summary
    }
}

struct MediaNewsResponse: Codable {
    let stockId: String
    let stockName: String
    let source: String
    let items: [MediaNewsItem]

    enum CodingKeys: String, CodingKey {
        case stockId = "stock_id"
        case stockName = "stock_name"
        case source, items
    }
}

struct RevenuePoint: Codable, Identifiable, Hashable {
    var id: String { label }
    let label: String
    let year: Int
    let month: Int?
    let revenueBillion: Double
    let momPct: Double?
    let yoyPct: Double?
    let cumYoyPct: Double?
    let price: Double

    enum CodingKeys: String, CodingKey {
        case label, year, month, price
        case revenueBillion = "revenue_billion"
        case momPct = "mom_pct"
        case yoyPct = "yoy_pct"
        case cumYoyPct = "cum_yoy_pct"
    }
}

struct RevenueResponse: Codable {
    let stockId: String
    let mode: String
    let latestYear: Int
    let points: [RevenuePoint]
    let table: [RevenuePoint]

    enum CodingKeys: String, CodingKey {
        case stockId = "stock_id"
        case mode
        case latestYear = "latest_year"
        case points, table
    }
}

struct DividendPoint: Codable, Identifiable, Hashable {
    var id: String { label }
    let label: String
    let year: Int
    let cashDividend: Double
    let stockDividend: Double
    let totalDividend: Double
    let cashYieldPct: Double
    let exDate: String

    enum CodingKeys: String, CodingKey {
        case label, year
        case cashDividend = "cash_dividend"
        case stockDividend = "stock_dividend"
        case totalDividend = "total_dividend"
        case cashYieldPct = "cash_yield_pct"
        case exDate = "ex_date"
    }
}

struct DividendResponse: Codable {
    let stockId: String
    let points: [DividendPoint]
    let table: [DividendPoint]

    enum CodingKeys: String, CodingKey {
        case stockId = "stock_id"
        case points, table
    }
}

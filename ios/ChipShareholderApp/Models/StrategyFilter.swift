import Foundation

struct StrategyPreset: Codable, Identifiable, Hashable {
    let id: String
    let name: String
    let subtitle: String
    let description: String
    let isVipOnly: Bool
    let tags: [String]
    let matchCount: Int

    enum CodingKeys: String, CodingKey {
        case id, name, subtitle, description
        case isVipOnly = "is_vip_only"
        case tags
        case matchCount = "match_count"
    }
}

struct StrategyScreenRequest: Codable {
    var presetId: String? = nil
    var market: String = "ALL"
    var majorThresholdLots: Int = 1000
    var minMajorWowPct: Double = 0.0
    var minMajorUpWeeks: Int = 0
    var requireMinorDown: Bool = false
    var requireInsiderStable: Bool = false
    var minInsiderPct: Double = 0.0
    var minInst5dNet: Int = 0
    var minForeignTrustBuyDays: Int = 0
    var requireMarginUp: Bool = false
    var excludeLowVolume: Bool = true
    var minVolumeLots: Int = 300

    enum CodingKeys: String, CodingKey {
        case presetId = "preset_id"
        case market
        case majorThresholdLots = "major_threshold_lots"
        case minMajorWowPct = "min_major_wow_pct"
        case minMajorUpWeeks = "min_major_up_weeks"
        case requireMinorDown = "require_minor_down"
        case requireInsiderStable = "require_insider_stable"
        case minInsiderPct = "min_insider_pct"
        case minInst5dNet = "min_inst_5d_net"
        case minForeignTrustBuyDays = "min_foreign_trust_buy_days"
        case requireMarginUp = "require_margin_up"
        case excludeLowVolume = "exclude_low_volume"
        case minVolumeLots = "min_volume_lots"
    }
}

struct StrategyMatchedStock: Codable, Identifiable, Hashable {
    var id: String { stockId }
    let stockId: String
    let name: String
    let market: String
    let industry: String
    let price: Double
    let changePct: Double
    let volume: Int
    let majorRatioPct: Double
    let majorRatioWow: Double
    let minorRatioWow: Double
    let inst5dNet: Int
    let foreignTrustBuyDays: Int
    let insiderHoldingPct: Double
    let matchedReasons: [String]

    enum CodingKeys: String, CodingKey {
        case stockId = "stock_id"
        case name, market, industry, price
        case changePct = "change_pct"
        case volume
        case majorRatioPct = "major_ratio_pct"
        case majorRatioWow = "major_ratio_wow"
        case minorRatioWow = "minor_ratio_wow"
        case inst5dNet = "inst_5d_net"
        case foreignTrustBuyDays = "foreign_trust_buy_days"
        case insiderHoldingPct = "insider_holding_pct"
        case matchedReasons = "matched_reasons"
    }
}

struct StrategyScreenResponse: Codable {
    let presetId: String?
    let tradeDate: String?
    let tdccDate: String?
    let totalMatched: Int
    let items: [StrategyMatchedStock]

    enum CodingKeys: String, CodingKey {
        case presetId = "preset_id"
        case tradeDate = "trade_date"
        case tdccDate = "tdcc_date"
        case totalMatched = "total_matched"
        case items
    }
}

struct AlertRule: Codable, Identifiable, Hashable {
    let id: Int
    let stockId: String
    let stockName: String
    let alertType: String // price_above / price_below / major_chip_jump
    let thresholdValue: Double
    let isEnabled: Bool
    let createdAt: String

    enum CodingKeys: String, CodingKey {
        case id
        case stockId = "stock_id"
        case stockName = "stock_name"
        case alertType = "alert_type"
        case thresholdValue = "threshold_value"
        case isEnabled = "is_enabled"
        case createdAt = "created_at"
    }

    var typeDisplay: String {
        switch alertType {
        case "price_above": return "股價突破"
        case "price_below": return "股價跌破"
        case "major_chip_jump": return "大戶週增達"
        default: return alertType
        }
    }
}

struct TrackedBroker: Codable, Identifiable, Hashable {
    let id: Int
    let brokerCode: String
    let brokerName: String
    let note: String
    let createdAt: String

    enum CodingKeys: String, CodingKey {
        case id
        case brokerCode = "broker_code"
        case brokerName = "broker_name"
        case note
        case createdAt = "created_at"
    }
}

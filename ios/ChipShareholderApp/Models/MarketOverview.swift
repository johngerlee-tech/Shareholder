import Foundation

enum MarketScope: String, CaseIterable, Identifiable {
    case all = "ALL"
    case twse = "TWSE"
    case tpex = "TPEx"
    case emerging = "EMERGING"

    var id: String { rawValue }
    var title: String {
        switch self {
        case .all: return "全部"
        case .twse: return "上市"
        case .tpex: return "上櫃"
        case .emerging: return "興櫃"
        }
    }
}

enum RankingDimension: String, CaseIterable, Identifiable {
    case tdccMajor = "tdcc_major"
    case institutional = "institutional"
    case momentum = "momentum"
    case alertSpecial = "alert_special"

    var id: String { rawValue }
    var title: String {
        switch self {
        case .tdccMajor: return "集保大股東"
        case .institutional: return "法人籌碼"
        case .momentum: return "行情熱度"
        case .alertSpecial: return "警示特殊"
        }
    }

    var badgeText: String {
        self == .tdccMajor ? "週更" : "日更"
    }
}

struct MarketOverview: Codable {
    let tradeDate: String
    let tdccDataDate: String?
    let taiexClose: Double
    let taiexChange: Double
    let taiexChangePct: Double
    let taiexVolumeBillion: Double
    let tpexClose: Double
    let tpexChange: Double
    let tpexChangePct: Double
    let tpexVolumeBillion: Double
    let advancingCount: Int
    let decliningCount: Int
    let unchangedCount: Int
    let foreignNetBillion: Double
    let trustNetBillion: Double
    let dealerNetBillion: Double
    let marginBalanceBillion: Double
    let marginChangeBillion: Double
    let shortBalanceLots: Int
    let shortChangeLots: Int
    let txForeignOiNet: Int
    let txForeignOiChange: Int
    let mtxRetailRatioPct: Double

    enum CodingKeys: String, CodingKey {
        case tradeDate = "trade_date"
        case tdccDataDate = "tdcc_data_date"
        case taiexClose = "taiex_close"
        case taiexChange = "taiex_change"
        case taiexChangePct = "taiex_change_pct"
        case taiexVolumeBillion = "taiex_volume_billion"
        case tpexClose = "tpex_close"
        case tpexChange = "tpex_change"
        case tpexChangePct = "tpex_change_pct"
        case tpexVolumeBillion = "tpex_volume_billion"
        case advancingCount = "advancing_count"
        case decliningCount = "declining_count"
        case unchangedCount = "unchanged_count"
        case foreignNetBillion = "foreign_net_billion"
        case trustNetBillion = "trust_net_billion"
        case dealerNetBillion = "dealer_net_billion"
        case marginBalanceBillion = "margin_balance_billion"
        case marginChangeBillion = "margin_change_billion"
        case shortBalanceLots = "short_balance_lots"
        case shortChangeLots = "short_change_lots"
        case txForeignOiNet = "tx_foreign_oi_net"
        case txForeignOiChange = "tx_foreign_oi_change"
        case mtxRetailRatioPct = "mtx_retail_ratio_pct"
    }

    var totalInstBillion: Double {
        foreignNetBillion + trustNetBillion + dealerNetBillion
    }
}

struct RankingItem: Codable, Identifiable, Hashable {
    var id: String { "\(rank)-\(stockId)" }
    let rank: Int
    let stockId: String
    let name: String
    let market: String
    let price: Double
    let change: Double
    let changePct: Double
    let volume: Int
    let isAttention: Bool
    let isDisposition: Bool
    let primaryLabel: String
    let primaryValue: Double
    let primaryDisplay: String
    let secondaryLabel: String
    let secondaryValue: Double
    let secondaryDisplay: String
    let targetTab: String

    enum CodingKeys: String, CodingKey {
        case rank
        case stockId = "stock_id"
        case name, market, price, change
        case changePct = "change_pct"
        case volume
        case isAttention = "is_attention"
        case isDisposition = "is_disposition"
        case primaryLabel = "primary_label"
        case primaryValue = "primary_value"
        case primaryDisplay = "primary_display"
        case secondaryLabel = "secondary_label"
        case secondaryValue = "secondary_value"
        case secondaryDisplay = "secondary_display"
        case targetTab = "target_tab"
    }

    var marketShortLabel: String {
        switch market {
        case "TWSE": return "市"
        case "TPEx": return "櫃"
        case "EMERGING": return "興"
        default: return market
        }
    }
}

struct RankingResponse: Codable {
    let market: String
    let dimension: String
    let periodDays: Int
    let dataDate: String?
    let dateLabel: String
    let totalCount: Int
    let items: [RankingItem]

    enum CodingKeys: String, CodingKey {
        case market, dimension
        case periodDays = "period_days"
        case dataDate = "data_date"
        case dateLabel = "date_label"
        case totalCount = "total_count"
        case items
    }
}

import Foundation

struct Fundamental: Codable, Hashable {
    let period: String
    let monthlyRevenueMillion: Double
    let revenueYoyPct: Double
    let grossMarginPct: Double
    let operatingMarginPct: Double
    let netMarginPct: Double
    let roePct: Double
    let roaPct: Double
    let eps: Double
    let peRatio: Double
    let insiderHoldingPct: Double
    let insiderChangePct: Double

    enum CodingKeys: String, CodingKey {
        case period
        case monthlyRevenueMillion = "monthly_revenue_million"
        case revenueYoyPct = "revenue_yoy_pct"
        case grossMarginPct = "gross_margin_pct"
        case operatingMarginPct = "operating_margin_pct"
        case netMarginPct = "net_margin_pct"
        case roePct = "roe_pct"
        case roaPct = "roa_pct"
        case eps
        case peRatio = "pe_ratio"
        case insiderHoldingPct = "insider_holding_pct"
        case insiderChangePct = "insider_change_pct"
    }
}

struct SupportResistance: Codable, Hashable {
    let supportPrice: Double
    let resistancePrice: Double
    let pivotPrice: Double

    enum CodingKeys: String, CodingKey {
        case supportPrice = "support_price"
        case resistancePrice = "resistance_price"
        case pivotPrice = "pivot_price"
    }
}

struct StockSummary: Codable, Identifiable, Hashable {
    var id: String { stockId }
    let stockId: String
    let name: String
    let market: String
    let industry: String
    let capitalBillion: Double
    let isAttention: Bool
    let isDisposition: Bool
    let price: Double
    let change: Double
    let changePct: Double
    let volume: Int
    let sparkline: [Double]
    let chipSummary: ChipSummary?
    let fundamental: Fundamental?

    enum CodingKeys: String, CodingKey {
        case stockId = "stock_id"
        case name, market, industry
        case capitalBillion = "capital_billion"
        case isAttention = "is_attention"
        case isDisposition = "is_disposition"
        case price, change
        case changePct = "change_pct"
        case volume, sparkline
        case chipSummary = "chip_summary"
        case fundamental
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

struct StockNews: Codable, Identifiable, Hashable {
    let id: Int
    let title: String
    let source: String
    let publishedAt: String
    let url: String
    let sentiment: String
    let summary: String

    enum CodingKeys: String, CodingKey {
        case id, title, source
        case publishedAt = "published_at"
        case url, sentiment, summary
    }
}

struct StockDetailResponse: Codable {
    let stock: StockSummary
    let keyLevels: SupportResistance?
    let latestInstitutional: DailyInstitutional?
    let topBuyBrokers: [BrokerBranch]
    let topSellBrokers: [BrokerBranch]
    let news: [StockNews]

    enum CodingKeys: String, CodingKey {
        case stock
        case keyLevels = "key_levels"
        case latestInstitutional = "latest_institutional"
        case topBuyBrokers = "top_buy_brokers"
        case topSellBrokers = "top_sell_brokers"
        case news
    }
}

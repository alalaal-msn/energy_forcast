import pandas as pd
import numpy as np
import sys
import os

ORACLE_CONNECTOR_URL = os.environ.get(
    "ORACLE_CONNECTOR_URL",
    "http://host.docker.internal:8010"
)


def get_future_weather(target_date, history_df):
    history_df = history_df.copy()
    history_df['timestamp'] = pd.to_datetime(history_df['timestamp'])
    mask = (history_df['timestamp'].dt.hour == target_date.hour) & \
           (history_df['timestamp'].dt.month == target_date.month)
    matched = history_df[mask]
    if len(matched) > 0:
        return float(matched['temperature'].mean()), float(matched['humidity'].mean())
    return float(history_df['temperature'].mean()), float(history_df['humidity'].mean())


def get_future_holiday_via_api(target_date, oracle_connector_url=None) -> int:
    if oracle_connector_url is None:
        oracle_connector_url = ORACLE_CONNECTOR_URL
    try:
        import httpx
    except ImportError:
        pass
    else:
        date_str = target_date.strftime("%Y-%m-%d") if hasattr(target_date, 'strftime') else str(target_date)
        try:
            with httpx.Client(timeout=3.0) as client:
                resp = client.get(f"{oracle_connector_url}/holiday", params={"date": date_str})
                if resp.status_code == 200:
                    return resp.json()['is_holiday']
        except Exception:
            pass
    try:
        import holidays
        dt = target_date if hasattr(target_date, 'date') else pd.Timestamp(target_date)
        return 1 if dt.date() in holidays.China(years=dt.year) else 0
    except Exception:
        pass
    return 0


def get_future_daily_features_api(start_date=None, end_date=None,
                                  oracle_connector_url=None) -> dict:
    """从 Oracle DAY_PREDICTED_FEATURE_DATA 获取未来日期的预测特征。
    返回 { 'YYYY-MM-DD': {is_holiday, is_overday, qiwen_h, qiwen_l, xiangdushidu}, ... }
    """
    if oracle_connector_url is None:
        oracle_connector_url = ORACLE_CONNECTOR_URL
    try:
        import httpx
        params = {}
        if start_date:
            params['start_date'] = start_date
        if end_date:
            params['end_date'] = end_date
        with httpx.Client(timeout=5.0) as client:
            resp = client.get(f"{oracle_connector_url}/daily-features", params=params)
            if resp.status_code == 200:
                data = resp.json()
                if data.get('status') == 'success':
                    features = data.get('features', [])
                    result = {}
                    for f in features:
                        d = f['date'][:10]
                        result[d] = {
                            'is_holiday': 1 if f.get('is_holiday') else 0,
                            'is_overday': 1 if f.get('is_overday') else 0,
                            'qiwen_h': f.get('qiwen_h'),
                            'qiwen_l': f.get('qiwen_l'),
                            'xiangdushidu': f.get('xiangdushidu'),
                        }
                    return result
    except Exception:
        pass
    return {}


def _time_features_from_date(dt):
    dow = dt.dayofweek
    return {
        'day_of_week': dow, 'day_of_month': dt.day, 'month': dt.month,
        'day_of_year': dt.dayofyear, 'is_weekend': 1 if dow >= 5 else 0,
        'dow_sin': np.sin(2 * np.pi * dow / 7),
        'dow_cos': np.cos(2 * np.pi * dow / 7),
        'month_sin': np.sin(2 * np.pi * dt.month / 12),
        'month_cos': np.cos(2 * np.pi * dt.month / 12),
        'doy_sin': np.sin(2 * np.pi * dt.dayofyear / 365),
        'doy_cos': np.cos(2 * np.pi * dt.dayofyear / 365),
    }


def get_daily_feature_cols() -> list:
    return [
        "day_of_week", "day_of_month", "month",
        "is_holiday", "is_overday",
        "avg_temperature", "avg_humidity",
        "qiwen_h", "qiwen_l", "xiangdushidu",
        "lag_1", "lag_7", "lag_14", "lag_30", "lag_365",
        "rolling_mean_7", "rolling_std_7", "rolling_mean_30", "rolling_mean_365",
        "day_of_year", "is_weekend",
        "dow_sin", "dow_cos", "month_sin", "month_cos", "doy_sin", "doy_cos",
    ]


def _clip_outliers(s: pd.Series, lower: float = 0.01, upper: float = 0.99) -> pd.Series:
    lo, hi = s.quantile(lower), s.quantile(upper)
    return s.clip(lo, hi)


def build_daily_nextday_features(df):
    """Build one-step-ahead training samples: predict day i+1 from day i."""
    df = df.copy()
    df['date'] = pd.to_datetime(df['date'])
    df = df.sort_values('date').reset_index(drop=True)

    if 'is_holiday' not in df.columns:
        try:
            import holidays
            df['is_holiday'] = df['date'].apply(lambda x: 1 if x.date() in holidays.China(years=x.year) else 0)
        except Exception:
            df['is_holiday'] = 0

    # Winsorize load_kwh to limit outlier impact
    df['load_kwh'] = _clip_outliers(df['load_kwh'], 0.01, 0.99)

    monthly_weather = df.groupby(df['date'].dt.month)[
        ['avg_temperature', 'avg_humidity', 'qiwen_h', 'qiwen_l', 'xiangdushidu']
    ].mean()
    fill_temp = df['avg_temperature'].mean()
    fill_hum = df['avg_humidity'].mean()
    fill_qh = df['qiwen_h'].mean() if 'qiwen_h' in df.columns else fill_temp
    fill_ql = df['qiwen_l'].mean() if 'qiwen_l' in df.columns else fill_temp
    fill_xsd = df['xiangdushidu'].mean() if 'xiangdushidu' in df.columns else fill_hum
    monthly_weather = monthly_weather.fillna({
        'avg_temperature': fill_temp, 'avg_humidity': fill_hum,
        'qiwen_h': fill_qh, 'qiwen_l': fill_ql, 'xiangdushidu': fill_xsd,
    })

    rows = []
    n = len(df)
    vals = df['load_kwh'].values

    for i in range(7, n - 1):
        date_i = df.iloc[i]['date']
        feat = _time_features_from_date(date_i)
        feat['is_holiday'] = int(df.iloc[i]['is_holiday'])
        feat['is_overday'] = int(df.iloc[i].get('is_overday', 0))

        # Clipped lag values
        feat['lag_1'] = float(vals[i - 1])
        feat['lag_7'] = float(vals[i - 7])
        feat['lag_14'] = float(vals[i - 14])
        feat['lag_30'] = float(vals[i - 30]) if i >= 30 else float(vals[0])
        feat['lag_365'] = float(vals[i - 365]) if i >= 365 else float(vals[0])

        feat['rolling_mean_7'] = float(vals[i - 6:i + 1].mean())
        feat['rolling_std_7'] = float(vals[i - 6:i + 1].std())
        feat['rolling_mean_30'] = float(vals[max(0, i - 29):i + 1].mean())
        feat['rolling_mean_365'] = float(vals[max(0, i - 364):i + 1].mean())

        # Use actual daily weather for training
        temp = df.iloc[i].get('avg_temperature')
        hum = df.iloc[i].get('avg_humidity')
        feat['avg_temperature'] = float(temp) if pd.notna(temp) else fill_temp
        feat['avg_humidity'] = float(hum) if pd.notna(hum) else fill_hum

        qh = df.iloc[i].get('qiwen_h')
        ql = df.iloc[i].get('qiwen_l')
        xsd = df.iloc[i].get('xiangdushidu')
        feat['qiwen_h'] = float(qh) if pd.notna(qh) else fill_qh
        feat['qiwen_l'] = float(ql) if pd.notna(ql) else fill_ql
        feat['xiangdushidu'] = float(xsd) if pd.notna(xsd) else fill_xsd

        feat['target_kwh'] = float(vals[i + 1])
        rows.append(feat)

    result = pd.DataFrame(rows)
    result = result.sample(frac=1, random_state=42).reset_index(drop=True)
    return result


def create_daily_prediction_rows(df, ahead_days=None, future_features=None):
    """Build feature rows for recursive daily prediction. Each call predicts ONE day ahead.
    future_features: dict from get_future_daily_features_api(), keyed by 'YYYY-MM-DD'
    """
    if ahead_days is None:
        ahead_days = 1

    df = df.copy()
    df['date'] = pd.to_datetime(df['date'])
    df = df.sort_values('date').reset_index(drop=True)

    monthly_weather = df.groupby(df['date'].dt.month)[
        ['avg_temperature', 'avg_humidity', 'qiwen_h', 'qiwen_l', 'xiangdushidu']
    ].mean()
    fill_temp = df['avg_temperature'].mean()
    fill_hum = df['avg_humidity'].mean()
    fill_qh = df['qiwen_h'].mean() if 'qiwen_h' in df.columns else fill_temp
    fill_ql = df['qiwen_l'].mean() if 'qiwen_l' in df.columns else fill_temp
    fill_xsd = df['xiangdushidu'].mean() if 'xiangdushidu' in df.columns else fill_hum
    monthly_weather = monthly_weather.fillna({
        'avg_temperature': fill_temp, 'avg_humidity': fill_hum,
        'qiwen_h': fill_qh, 'qiwen_l': fill_ql, 'xiangdushidu': fill_xsd,
    })

    n = len(df)
    vals = df['load_kwh'].values
    last_date = df.iloc[-1]['date']

    rows = []
    for d in range(1, ahead_days + 1):
        target_date = last_date + pd.Timedelta(days=d)
        anchor_idx = n - ahead_days + d - 1

        feat = _time_features_from_date(target_date)
        date_key = target_date.strftime('%Y-%m-%d')

        # Use future_features from Oracle if available
        if future_features and date_key in future_features:
            ff = future_features[date_key]
            feat['is_holiday'] = ff['is_holiday']
            feat['is_overday'] = ff['is_overday']
            qh = ff.get('qiwen_h')
            ql = ff.get('qiwen_l')
            xsd = ff.get('xiangdushidu')
            feat['qiwen_h'] = float(qh) if qh is not None else fill_qh
            feat['qiwen_l'] = float(ql) if ql is not None else fill_ql
            feat['xiangdushidu'] = float(xsd) if xsd is not None else fill_xsd
            feat['avg_temperature'] = (feat['qiwen_h'] + feat['qiwen_l']) / 2.0
            feat['avg_humidity'] = float(xsd) if xsd is not None else fill_xsd
        else:
            feat['is_holiday'] = get_future_holiday_via_api(target_date)
            feat['is_overday'] = 0
            m = target_date.month
            if m in monthly_weather.index:
                feat['avg_temperature'] = float(monthly_weather.loc[m, 'avg_temperature'])
                feat['avg_humidity'] = float(monthly_weather.loc[m, 'avg_humidity'])
                feat['qiwen_h'] = float(monthly_weather.loc[m, 'qiwen_h'])
                feat['qiwen_l'] = float(monthly_weather.loc[m, 'qiwen_l'])
                feat['xiangdushidu'] = float(monthly_weather.loc[m, 'xiangdushidu'])
            else:
                feat['avg_temperature'] = fill_temp
                feat['avg_humidity'] = fill_hum
                feat['qiwen_h'] = fill_qh
                feat['qiwen_l'] = fill_ql
                feat['xiangdushidu'] = fill_xsd

        if anchor_idx >= 1:
            feat['lag_1'] = float(vals[anchor_idx - 1])
        else:
            feat['lag_1'] = float(vals[0])

        for k in [7, 14, 30, 365]:
            idx = anchor_idx - k
            feat[f'lag_{k}'] = float(vals[idx]) if idx >= 0 else float(vals[0])

        feat['rolling_mean_7'] = float(vals[max(0, anchor_idx - 6):anchor_idx + 1].mean())
        feat['rolling_std_7'] = float(vals[max(0, anchor_idx - 6):anchor_idx + 1].std())
        feat['rolling_mean_30'] = float(vals[max(0, anchor_idx - 29):anchor_idx + 1].mean())
        feat['rolling_mean_365'] = float(vals[max(0, anchor_idx - 364):anchor_idx + 1].mean())

        rows.append(feat)

    return pd.DataFrame(rows)


def create_features(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df['timestamp'] = pd.to_datetime(df['timestamp'])
    df = df.sort_values('timestamp')

    df['hour_of_day'] = df['timestamp'].dt.hour
    df['day_of_week'] = df['timestamp'].dt.dayofweek
    df['day_of_month'] = df['timestamp'].dt.day
    df['month'] = df['timestamp'].dt.month
    df['day_of_year'] = df['timestamp'].dt.dayofyear
    df['week_of_year'] = df['timestamp'].dt.isocalendar().week
    df['is_weekend'] = df['day_of_week'].isin([5, 6]).astype(int)

    if 'is_holiday' not in df.columns:
        try:
            import holidays
            df['is_holiday'] = df['timestamp'].apply(
                lambda x: 1 if x.date() in holidays.China(years=x.year) else 0
            )
        except Exception:
            df['is_holiday'] = 0

    df['hour_sin'] = np.sin(2 * np.pi * df['hour_of_day'] / 24)
    df['hour_cos'] = np.cos(2 * np.pi * df['hour_of_day'] / 24)
    df['dow_sin'] = np.sin(2 * np.pi * df['day_of_week'] / 7)
    df['dow_cos'] = np.cos(2 * np.pi * df['day_of_week'] / 7)
    df['month_sin'] = np.sin(2 * np.pi * df['month'] / 12)
    df['month_cos'] = np.cos(2 * np.pi * df['month'] / 12)
    df['doy_sin'] = np.sin(2 * np.pi * df['day_of_year'] / 365)
    df['doy_cos'] = np.cos(2 * np.pi * df['day_of_year'] / 365)

    df['lag_1'] = df['load_kw'].shift(1)
    df['lag_7'] = df['load_kw'].shift(7)
    df['lag_24'] = df['load_kw'].shift(24)
    df['lag_168'] = df['load_kw'].shift(168)
    df['lag_336'] = df['load_kw'].shift(336)
    df['lag_720'] = df['load_kw'].shift(720)

    df['rolling_mean_24'] = df['load_kw'].rolling(24).mean()
    df['rolling_std_24'] = df['load_kw'].rolling(24).std()
    df['rolling_mean_168'] = df['load_kw'].rolling(168).mean()
    df['rolling_mean_720'] = df['load_kw'].rolling(720).mean()

    df = df.fillna(0)
    return df


def get_feature_cols() -> list:
    return [
        "hour_of_day", "day_of_week", "day_of_month", "month",
        "is_holiday", "temperature", "humidity",
        "lag_1", "lag_7", "lag_24", "lag_168", "lag_336", "lag_720",
        "rolling_mean_24", "rolling_std_24", "rolling_mean_168", "rolling_mean_720",
        "day_of_year", "week_of_year", "is_weekend",
        "hour_sin", "hour_cos", "dow_sin", "dow_cos",
        "month_sin", "month_cos", "doy_sin", "doy_cos"
    ]

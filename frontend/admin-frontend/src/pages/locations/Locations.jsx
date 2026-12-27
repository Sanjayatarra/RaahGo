import { useState, useEffect } from 'react';
import { Plus, Trash2, MapPin, Undo2, Eraser, CheckCircle2, XCircle, Power } from 'lucide-react';
import { MapContainer, TileLayer, Polygon, Marker, Circle, useMapEvents, useMap } from 'react-leaflet';
import 'leaflet/dist/leaflet.css';
import DataTable from '../../components/shared/DataTable';
import PageHeader from '../../components/shared/PageHeader';
import StatusBadge from '../../components/shared/StatusBadge';
import Modal from '../../components/shared/Modal';
import { useApi, LoadingState, ErrorState } from '../../hooks/useApi';
import { locationsAPI, serviceAreasAPI } from '../../api/client';
import INDIA_STATES_CITIES from '../../data/indiaStatesCities.json';

function MapClickHandler({ onAddPoint }) {
  useMapEvents({
    click(e) {
      onAddPoint([Number(e.latlng.lat.toFixed(6)), Number(e.latlng.lng.toFixed(6))]);
    },
  });
  return null;
}

function MapFlyTo({ target }) {
  const map = useMap();
  useEffect(() => {
    if (target && Array.isArray(target.center) && target.center.length === 2) {
      map.flyTo(target.center, target.zoom || 12, { duration: 1.0 });
    }
  }, [target, map]);
  return null;
}

const DEFAULT_CENTER = [28.4595, 77.0266];

const INDIA_STATES = Object.keys(INDIA_STATES_CITIES).sort();

export default function Locations() {
  const [tab, setTab] = useState('geofences');
  const [showModal, setShowModal] = useState(false);
  const [cityForm, setCityForm] = useState({ name: '', state: '' });
  const [customCityMode, setCustomCityMode] = useState(false);
  const [zoneForm, setZoneForm] = useState({ name: '', city: 'Delhi', type: 'service' });
  const [submitting, setSubmitting] = useState(false);

  // Geofence ServiceArea state
  const [areas, setAreas] = useState([]);
  const [loadingAreas, setLoadingAreas] = useState(false);
  const [editingAreaId, setEditingAreaId] = useState(null);
  const [areaForm, setAreaForm] = useState({
    name: '',
    city: '',
    radius_km: 20,
    is_active: true,
    enforce_dropoff: false,
    description: '',
    polygon_geojson: [],
  });
  const [testPoint, setTestPoint] = useState({ lat: '28.4595', lng: '77.0266' });
  const [testResult, setTestResult] = useState(null);
  const [mapTarget, setMapTarget] = useState(null);
  const [locatingCity, setLocatingCity] = useState(false);

  const flyToCity = async (cityName) => {
    if (!cityName) return;
    const cityObj = cities.find(c => c.name === cityName);
    const query = cityObj?.state ? `${cityName}, ${cityObj.state}, India` : `${cityName}, India`;
    setLocatingCity(true);
    try {
      // 1. Try backend location search API
      const res = await fetch(`/api/v1/services/location/search/?q=${encodeURIComponent(query)}`);
      if (res.ok) {
        const data = await res.json();
        const first = Array.isArray(data) ? data[0] : (Array.isArray(data?.results) ? data.results[0] : null);
        if (first?.coordinates?.length === 2) {
          const lat = Number(first.coordinates[1]);
          const lng = Number(first.coordinates[0]);
          setMapTarget({ center: [lat, lng], zoom: 12, ts: Date.now() });
          setTestPoint({ lat: lat.toFixed(4), lng: lng.toFixed(4) });
          return;
        }
      }
      // 2. Fallback to OpenStreetMap Nominatim directly (in case geofence filtered out a brand-new city)
      const nomRes = await fetch(
        `https://nominatim.openstreetmap.org/search?q=${encodeURIComponent(query)}&format=json&limit=1&countrycodes=in`
      );
      if (nomRes.ok) {
        const nomData = await nomRes.json();
        if (nomData?.[0]?.lat && nomData?.[0]?.lon) {
          const lat = Number(nomData[0].lat);
          const lng = Number(nomData[0].lon);
          setMapTarget({ center: [lat, lng], zoom: 12, ts: Date.now() });
          setTestPoint({ lat: lat.toFixed(4), lng: lng.toFixed(4) });
        }
      }
    } catch (e) {
      console.log('flyToCity error:', e);
    } finally {
      setLocatingCity(false);
    }
  };

  const { data: citiesData, loading: loadingCities, error: errorCities, refetch: refetchCities } = useApi(locationsAPI.cities);
  const { data: zonesData, loading: loadingZones, error: errorZones, refetch: refetchZones } = useApi(locationsAPI.zones);

  const cities = Array.isArray(citiesData) ? citiesData : (citiesData?.results || []);
  const zones = Array.isArray(zonesData) ? zonesData : (zonesData?.results || []);

  const fetchAreas = async () => {
    setLoadingAreas(true);
    try {
      const res = await serviceAreasAPI.list(true);
      const list = Array.isArray(res.data) ? res.data : (res.data?.results || []);
      setAreas(list);
    } catch (e) {
      console.log('ServiceAreas fetch error:', e);
    } finally {
      setLoadingAreas(false);
    }
  };

  useEffect(() => {
    fetchAreas();
  }, []);

  const handleAddPolygonPoint = (pt) => {
    setAreaForm(prev => ({
      ...prev,
      polygon_geojson: [...(prev.polygon_geojson || []), pt],
    }));
  };

  const resetAreaForm = () => {
    setEditingAreaId(null);
    setAreaForm({
      name: '',
      city: '',
      radius_km: 20,
      is_active: true,
      enforce_dropoff: false,
      description: '',
      polygon_geojson: [],
    });
  };

  const handleSaveArea = async () => {
    if (!areaForm.name.trim()) {
      alert('Please enter a Service Area name.');
      return;
    }
    if ((areaForm.polygon_geojson || []).length < 3) {
      alert('Click at least 3 points on the map to draw a polygon boundary.');
      return;
    }
    setSubmitting(true);
    try {
      const pts = areaForm.polygon_geojson;
      const avgLat = pts.reduce((s, p) => s + p[0], 0) / pts.length;
      const avgLng = pts.reduce((s, p) => s + p[1], 0) / pts.length;
      const payload = {
        ...areaForm,
        center_latitude: Number(avgLat.toFixed(6)),
        center_longitude: Number(avgLng.toFixed(6)),
      };
      if (editingAreaId) {
        await serviceAreasAPI.update(editingAreaId, payload);
      } else {
        await serviceAreasAPI.create(payload);
      }
      resetAreaForm();
      await fetchAreas();
    } catch (err) {
      alert(err?.response?.data?.name?.[0] || err?.response?.data?.detail || 'Failed to save service area');
    } finally {
      setSubmitting(false);
    }
  };

  const handleEditArea = (area) => {
    setEditingAreaId(area.id);
    const pts = Array.isArray(area.polygon_geojson) ? area.polygon_geojson : [];
    setAreaForm({
      name: area.name || '',
      city: area.city || '',
      radius_km: area.radius_km ?? 20,
      is_active: Boolean(area.is_active),
      enforce_dropoff: Boolean(area.enforce_dropoff),
      description: area.description || '',
      polygon_geojson: pts,
    });
    if (pts.length > 0) {
      const avgLat = pts.reduce((s, p) => s + Number(p[0]), 0) / pts.length;
      const avgLng = pts.reduce((s, p) => s + Number(p[1]), 0) / pts.length;
      setMapTarget({ center: [avgLat, avgLng], zoom: 12, ts: Date.now() });
    } else if (area.center_latitude && area.center_longitude) {
      setMapTarget({ center: [Number(area.center_latitude), Number(area.center_longitude)], zoom: 12, ts: Date.now() });
    }
  };

  const handleToggleArea = async (area) => {
    try {
      await serviceAreasAPI.update(area.id, { is_active: !area.is_active });
      await fetchAreas();
    } catch {
      alert('Failed to update area status');
    }
  };

  const handleDeleteArea = async (id) => {
    if (!confirm('Delete this service area geofence?')) return;
    try {
      await serviceAreasAPI.delete(id);
      if (editingAreaId === id) resetAreaForm();
      await fetchAreas();
    } catch {
      alert('Failed to delete service area');
    }
  };

  const handleTestPoint = async () => {
    try {
      const res = await serviceAreasAPI.check({
        lat: parseFloat(testPoint.lat),
        lng: parseFloat(testPoint.lng),
      });
      setTestResult(res.data);
    } catch {
      setTestResult({ allowed: false, message: 'Failed to test coordinates.' });
    }
  };

  const handleCreateCity = async () => {
    if (!cityForm.name) return;
    setSubmitting(true);
    try {
      await locationsAPI.createCity(cityForm);
      setShowModal(false);
      setCityForm({ name: '', state: '' });
      refetchCities();
    } catch {
      alert('Failed to add city');
    } finally {
      setSubmitting(false);
    }
  };

  const handleCreateZone = async () => {
    if (!zoneForm.name) return;
    setSubmitting(true);
    try {
      await locationsAPI.createZone(zoneForm);
      setShowModal(false);
      setZoneForm({ name: '', city: 'Delhi', type: 'service' });
      refetchZones();
    } catch {
      alert('Failed to add zone');
    } finally {
      setSubmitting(false);
    }
  };

  const handleDeleteCity = async (id) => {
    if (confirm('Delete this city?')) {
      try {
        await locationsAPI.deleteCity(id);
        refetchCities();
      } catch {
        alert('Failed to delete city');
      }
    }
  };

  const handleDeleteZone = async (id) => {
    if (confirm('Delete this zone?')) {
      try {
        await locationsAPI.deleteZone(id);
        refetchZones();
      } catch {
        alert('Failed to delete zone');
      }
    }
  };

  const CITY_COLS = [
    { key: 'name', label: 'City', render: v => <strong>{v}</strong> },
    { key: 'state', label: 'State' },
    { key: 'drivers', label: 'Drivers', render: v => <strong>{v}</strong> },
    { key: 'customers', label: 'Customers', render: v => (Number(v) || 0).toLocaleString() },
    { key: 'zones', label: 'Zones' },
    { key: 'launched', label: 'Launched', render: v => <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>{v}</span> },
    { key: 'status', label: 'Status', render: v => <StatusBadge status={v} /> },
    { key: 'actions', label: '', render: (_, row) => (
      <div style={{ display: 'flex', gap: 5 }}>
        <button className="btn btn-sm btn-danger" onClick={() => handleDeleteCity(row.id)}><Trash2 size={13} /></button>
      </div>
    )},
  ];

  const ZONE_COLS = [
    { key: 'name', label: 'Zone', render: v => <strong>{v}</strong> },
    { key: 'city', label: 'City', render: v => <span className="badge badge-primary">{v}</span> },
    { key: 'type', label: 'Type', render: v => <span className="badge badge-primary">{(v || '').replace('_',' ')}</span> },
    { key: 'drivers', label: 'Drivers' },
    { key: 'status', label: 'Status', render: v => <StatusBadge status={v} /> },
    { key: 'actions', label: '', render: (_, row) => (
      <div style={{ display: 'flex', gap: 5 }}>
        <button className="btn btn-sm btn-danger" onClick={() => handleDeleteZone(row.id)}><Trash2 size={13} /></button>
      </div>
    )},
  ];

  if (tab !== 'geofences' && (loadingCities || loadingZones)) return <LoadingState text="Loading locations & zones..." />;
  if (tab !== 'geofences' && (errorCities || errorZones)) return <ErrorState message={errorCities || errorZones} onRetry={() => { refetchCities(); refetchZones(); }} />;

  return (
    <div>
      <PageHeader title="Cities & Geofence Zones" subtitle="Draw custom service areas on the map and control where RaahGo operates" breadcrumb={['Locations']}>
        {tab !== 'geofences' && (
          <button className="btn btn-primary" onClick={() => setShowModal(true)}>
            <Plus size={15} /> {tab === 'cities' ? 'Add City' : 'Add Zone'}
          </button>
        )}
      </PageHeader>

      <div className="tabs">
        <button className={`tab${tab==='geofences'?' active':''}`} onClick={() => setTab('geofences')}>🧭 Service Areas Map ({areas.length})</button>
        <button className={`tab${tab==='cities'?' active':''}`} onClick={() => setTab('cities')}>🏙️ Cities ({cities.length})</button>
        <button className={`tab${tab==='zones'?' active':''}`} onClick={() => setTab('zones')}>🗺️ Zones ({zones.length})</button>
      </div>

      {tab === 'geofences' && (
        <div style={{ display: 'grid', gridTemplateColumns: '1.4fr 1fr', gap: 20 }}>
          {/* Interactive Polygon Map */}
          <div className="card" style={{ padding: 14 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <div>
                <h3 style={{ fontSize: 15, fontWeight: 700 }}>Click Map to Draw Custom Boundary</h3>
                <p style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                  Points selected: <strong>{areaForm.polygon_geojson.length}</strong> (minimum 3 points to save polygon)
                </p>
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <button
                  className="btn btn-sm btn-secondary"
                  onClick={() => setAreaForm(p => ({ ...p, polygon_geojson: p.polygon_geojson.slice(0, -1) }))}
                  disabled={areaForm.polygon_geojson.length === 0}
                >
                  <Undo2 size={13} /> Undo
                </button>
                <button
                  className="btn btn-sm btn-secondary"
                  onClick={() => setAreaForm(p => ({ ...p, polygon_geojson: [] }))}
                  disabled={areaForm.polygon_geojson.length === 0}
                >
                  <Eraser size={13} /> Clear
                </button>
              </div>
            </div>

            <div style={{ height: 440, borderRadius: 10, overflow: 'hidden', border: '1px solid var(--border-light)' }}>
              <MapContainer center={DEFAULT_CENTER} zoom={11} style={{ height: '100%', width: '100%' }}>
                <TileLayer url="/api/v1/services/tiles/{z}/{x}/{y}.png" />
                <MapClickHandler onAddPoint={handleAddPolygonPoint} />
                <MapFlyTo target={mapTarget} />

                {/* Existing saved areas */}
                {areas.map(a => {
                  const pts = Array.isArray(a.polygon_geojson) ? a.polygon_geojson : [];
                  if (a.id === editingAreaId) return null;
                  if (pts.length >= 3) {
                    return (
                      <Polygon
                        key={a.id}
                        positions={pts}
                        pathOptions={{
                          color: a.is_active ? '#16a34a' : '#94a3b8',
                          fillOpacity: a.is_active ? 0.18 : 0.08,
                        }}
                      />
                    );
                  }
                  if (a.center_latitude && a.center_longitude && a.radius_km) {
                    return (
                      <Circle
                        key={a.id}
                        center={[Number(a.center_latitude), Number(a.center_longitude)]}
                        radius={Number(a.radius_km) * 1000}
                        pathOptions={{ color: a.is_active ? '#16a34a' : '#94a3b8', fillOpacity: 0.15 }}
                      />
                    );
                  }
                  return null;
                })}

                {/* Currently drawing/editing polygon */}
                {areaForm.polygon_geojson.length >= 3 && (
                  <Polygon
                    positions={areaForm.polygon_geojson}
                    pathOptions={{ color: '#6c63ff', fillOpacity: 0.25 }}
                  />
                )}
                {areaForm.polygon_geojson.map((pt, idx) => (
                  <Marker key={idx} position={pt} />
                ))}
              </MapContainer>
            </div>

            {/* Test any coordinate */}
            <div style={{ marginTop: 14, paddingTop: 12, borderTop: '1px solid var(--border-light)', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 12, fontWeight: 600 }}>Test Coordinate:</span>
              <input className="form-control" style={{ width: 120 }} placeholder="Lat" value={testPoint.lat} onChange={e => setTestPoint(p => ({ ...p, lat: e.target.value }))} />
              <input className="form-control" style={{ width: 120 }} placeholder="Lng" value={testPoint.lng} onChange={e => setTestPoint(p => ({ ...p, lng: e.target.value }))} />
              <button className="btn btn-sm btn-primary" onClick={handleTestPoint}>Check Point</button>
              {testResult && (
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 12, color: testResult.allowed ? '#16a34a' : '#dc2626', fontWeight: 600 }}>
                  {testResult.allowed ? <CheckCircle2 size={14} /> : <XCircle size={14} />}
                  {testResult.allowed ? `Allowed (${testResult.service_area || 'All open'})` : testResult.message}
                </span>
              )}
            </div>
          </div>

          {/* Form + Saved Areas List */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <div className="card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
                <h3 style={{ fontSize: 15, fontWeight: 700 }}>{editingAreaId ? 'Edit Service Area' : 'New Service Area'}</h3>
                {editingAreaId && (
                  <button className="btn btn-sm btn-secondary" onClick={resetAreaForm}>Cancel Edit</button>
                )}
              </div>
              <div className="form-row">
                <div className="form-group">
                  <label className="form-label">Area Name</label>
                  <input className="form-control" value={areaForm.name} onChange={e => setAreaForm(p => ({ ...p, name: e.target.value }))} placeholder="e.g. Gurugram Core" />
                </div>
                <div className="form-group">
                  <label className="form-label">City {locatingCity && <span style={{ fontSize: 10, color: 'var(--accent-primary)' }}>(locating...)</span>}</label>
                  <select
                    className="form-control"
                    value={cities.some(c => c.name === areaForm.city) ? areaForm.city : (areaForm.city ? '__custom__' : '')}
                    onChange={e => {
                      const val = e.target.value;
                      if (val === '__custom__') return;
                      setAreaForm(p => ({ ...p, city: val }));
                      if (val) flyToCity(val);
                    }}
                  >
                    <option value="">-- Select City --</option>
                    {cities.map(c => (
                      <option key={c.id} value={c.name}>{c.name}</option>
                    ))}
                    {areaForm.city && !cities.some(c => c.name === areaForm.city) && (
                      <option value="__custom__">{areaForm.city}</option>
                    )}
                  </select>
                </div>
              </div>
              <div className="form-group">
                <label className="form-label">Description (optional)</label>
                <input className="form-control" value={areaForm.description} onChange={e => setAreaForm(p => ({ ...p, description: e.target.value }))} placeholder="Operating zone notes" />
              </div>
              <div style={{ display: 'flex', gap: 18, marginBottom: 14, fontSize: 13 }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                  <input type="checkbox" checked={areaForm.is_active} onChange={e => setAreaForm(p => ({ ...p, is_active: e.target.checked }))} />
                  Active
                </label>
                <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                  <input type="checkbox" checked={areaForm.enforce_dropoff} onChange={e => setAreaForm(p => ({ ...p, enforce_dropoff: e.target.checked }))} />
                  Also enforce dropoff inside area
                </label>
              </div>
              <button className="btn btn-primary" style={{ width: '100%' }} onClick={handleSaveArea} disabled={submitting}>
                {submitting ? 'Saving...' : (editingAreaId ? 'Update Service Area' : 'Save Service Area')}
              </button>
            </div>

            <div className="card">
              <h3 style={{ fontSize: 15, fontWeight: 700, marginBottom: 10 }}>Saved Service Areas ({areas.length})</h3>
              {loadingAreas ? (
                <p style={{ fontSize: 12, color: 'var(--text-muted)' }}>Loading...</p>
              ) : areas.length === 0 ? (
                <p style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                  No custom areas added yet. While empty, bookings are allowed everywhere. Draw a polygon on the map and save to enable restriction.
                </p>
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {areas.map(a => (
                    <div key={a.id} style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: 10, borderRadius: 8, border: '1px solid var(--border-light)' }}>
                      <div>
                        <div style={{ fontWeight: 600, fontSize: 13 }}>{a.name}</div>
                        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                          {a.city || 'Custom'} • {(a.polygon_geojson || []).length} points • {a.is_active ? 'Active' : 'Paused'}
                        </div>
                      </div>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <button className="btn btn-sm btn-secondary" title="Edit on map" onClick={() => handleEditArea(a)}>Edit</button>
                        <button className="btn btn-sm btn-secondary" title={a.is_active ? 'Pause' : 'Activate'} onClick={() => handleToggleArea(a)}>
                          <Power size={13} />
                        </button>
                        <button className="btn btn-sm btn-danger" title="Delete" onClick={() => handleDeleteArea(a.id)}>
                          <Trash2 size={13} />
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {tab === 'cities' && (
        <>
          <div className="grid-4 mb-24">
            {cities.filter(c => c.status === 'active').map(c => (
              <div key={c.id} className="stat-card" style={{ cursor: 'pointer' }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
                  <MapPin size={18} color="var(--accent-primary)" />
                  <StatusBadge status={c.status} />
                </div>
                <h3 style={{ fontSize: 16, fontWeight: 700 }}>{c.name}</h3>
                <p style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 12 }}>{c.state}</p>
                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12 }}>
                  <span>{c.drivers} drivers</span>
                  <span>{(Number(c.customers) || 0).toLocaleString()} users</span>
                </div>
              </div>
            ))}
          </div>
          <DataTable title="All Cities" columns={CITY_COLS} data={cities} searchKeys={['name','state']} />
        </>
      )}

      {tab === 'zones' && (
        <DataTable
          title="All Zones"
          columns={ZONE_COLS}
          data={zones}
          searchKeys={['name','city']}
          filters={[
            { key: 'city', label: 'City', options: cities.map(c=>({value:c.name,label:c.name})) },
            { key: 'type', label: 'Type', options: [{value:'service',label:'Service'},{value:'pickup_drop',label:'Pickup/Drop'},{value:'restricted',label:'Restricted'}] },
          ]}
        />
      )}

      {showModal && (
        <Modal title={tab === 'cities' ? 'Add City' : 'Add Zone'} onClose={() => setShowModal(false)}
          footer={<>
            <button className="btn btn-secondary" onClick={() => setShowModal(false)}>Cancel</button>
            <button className="btn btn-primary" onClick={tab === 'cities' ? handleCreateCity : handleCreateZone} disabled={submitting}>
              {submitting ? 'Saving...' : 'Save'}
            </button>
          </>}
        >
          {tab === 'cities' ? (
            <>
              <div className="form-row">
                <div className="form-group">
                  <label className="form-label">State</label>
                  <select
                    className="form-control"
                    value={cityForm.state}
                    onChange={e => {
                      setCityForm({ state: e.target.value, name: '' });
                      setCustomCityMode(false);
                    }}
                  >
                    <option value="">-- Select State --</option>
                    {INDIA_STATES.map(st => (
                      <option key={st} value={st}>{st}</option>
                    ))}
                  </select>
                </div>
                <div className="form-group">
                  <label className="form-label">City Name</label>
                  <select
                    className="form-control"
                    disabled={!cityForm.state}
                    value={customCityMode ? '__other__' : cityForm.name}
                    onChange={e => {
                      const val = e.target.value;
                      if (val === '__other__') {
                        setCustomCityMode(true);
                        setCityForm(prev => ({ ...prev, name: '' }));
                      } else {
                        setCustomCityMode(false);
                        setCityForm(prev => ({ ...prev, name: val }));
                      }
                    }}
                  >
                    <option value="">{cityForm.state ? '-- Select City --' : 'Select state first'}</option>
                    {(INDIA_STATES_CITIES[cityForm.state] || []).map(city => (
                      <option key={city} value={city}>{city}</option>
                    ))}
                    <option value="__other__">Other (type custom city)</option>
                  </select>
                </div>
              </div>
              {customCityMode && (
                <div className="form-group">
                  <label className="form-label">Custom City Name</label>
                  <input
                    className="form-control"
                    value={cityForm.name}
                    onChange={e => setCityForm(prev => ({ ...prev, name: e.target.value }))}
                    placeholder="e.g. Atarra"
                    autoFocus
                  />
                </div>
              )}
            </>
          ) : (
            <>
              <div className="form-row">
                <div className="form-group">
                  <label className="form-label">Zone Name</label>
                  <input className="form-control" value={zoneForm.name} onChange={e => setZoneForm({...zoneForm, name: e.target.value})} placeholder="e.g. Cyber City" />
                </div>
                <div className="form-group">
                  <label className="form-label">City</label>
                  <select className="form-control" value={zoneForm.city} onChange={e => setZoneForm({...zoneForm, city: e.target.value})}>
                    {cities.map(c => <option key={c.id} value={c.name}>{c.name}</option>)}
                  </select>
                </div>
              </div>
              <div className="form-group">
                <label className="form-label">Zone Type</label>
                <select className="form-control" value={zoneForm.type} onChange={e => setZoneForm({...zoneForm, type: e.target.value})}>
                  <option value="service">Service Area</option>
                  <option value="pickup_drop">Pickup/Drop Zone</option>
                  <option value="restricted">Restricted Area</option>
                </select>
              </div>
            </>
          )}
        </Modal>
      )}
    </div>
  );
}

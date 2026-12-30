import os
import io
from hmac import compare_digest as compare_report_token
import requests
import threading
import pandas as pd
from flask_cors import CORS
from datetime import datetime as dt
from swagger import initialize_swagger
from flask import Flask, render_template, request, jsonify, redirect, url_for, session, Response, stream_with_context

from models.demo import *
from models.cases import *
from models.users import *
from models.alerts import *
from models.folders import (
    add_viewer_to_folder as model_add_viewer_to_folder,
    remove_viewer_from_folder as model_remove_viewer_from_folder,
    add_editor_to_folder as model_add_editor_to_folder,
    remove_editor_from_folder as model_remove_editor_from_folder,
    add_case_to_folder as model_add_case_to_folder,
    remove_case_from_folder as model_remove_case_from_folder,
    get_folder as model_get_folder,
    rename_folder as model_rename_folder,
    delete_folder as model_delete_folder,
    list_folders as model_list_folders,
    create_folder as model_create_folder,
)
from models.documents import *
from models.notes import (
    create_note as model_create_note,
    update_note as model_update_note,
    delete_note as model_delete_note,
    get_note_by_id as model_get_note_by_id,
    get_notes_for_case as model_get_notes_for_case,
    get_notes_for_major_section as model_get_notes_for_major_section,
    validate_note_content as model_validate_note_content,
)
from models.infringements import *
from models.search_history import *
from models.infringements import (
    get_infringement_by_id as _model_get_infringement_by_id,
    get_infringements_by_ids as _model_get_infringements_by_ids,
    get_infringements_by_created_date as _model_get_infringements_by_created_date,
    get_infringements_by_parent_case_id as _model_get_infringements_by_parent_case_id,
    update_infringement_by_id as _model_update_infringement_by_id,
    delete_infringement_by_id as _model_delete_infringement_by_id,
)

from sources.USPTO import *
from sources.Gemini import *
from sources.OpenAlex import *
from sources.Sources import *

from database import *
from controller import *
from llm_processor import *
from data_processor import *
from env_controller import *
from live_search.liveSearchController import *
from file_controller import *


app = Flask(__name__, 
            static_folder='../Assets',
            template_folder='../Frontend')
CORS(app, origins="*")

# Set secret key for sessions
app.secret_key = os.environ.get('SECRET_KEY', 'your-secret-key-here')

# Configuration
app.config['PORT'] = int(os.environ.get('PORT', 5000))
app.config['DEBUG'] = os.environ.get('DEBUG', 'True').lower() == 'true'
app.config['ENVIRONMENT'] = os.environ.get('ENVIRONMENT', 'dev')

# Initialize Swagger
swagger = initialize_swagger(app)

# Helper function to generate chunks of data
def chunk_generator(data, chunk_size=8192):    
  for i in range(0, len(data), chunk_size):        
    yield data[i:i + chunk_size]

# Helper function to get user_id from header or session
def get_user_id():
    """
    Get user_id from X-User-ID header or session.
    Returns None if not found.
    """
    # First check header
    user_id = request.headers.get('X-User-ID')
    if user_id:
        return user_id
    
    # Fallback to session for backward compatibility
    if 'user_id' in session:
        return session['user_id']
    
    return None

# Routes for serving HTML pages
@app.route('/')
def index():
    """Serve the home page"""
    # try:
    #   print('Collections: ', getCollectionsFromDatabase(connect_to_database()))
    #   if not checkCollectionExists(connect_to_database(), getCaseDatabaseName()):
    #       print('\nCreating cases collection: ', createCollection(connect_to_database(), getCaseDatabaseName()))
    #   if not checkCollectionExists(connect_to_database(), 'patents'):
    #       print('\nCreating patents collection: ', createCollection(connect_to_database(), 'patents'))
    #   if not checkCollectionExists(connect_to_database(), getUserDatabaseName()):
    #       print('\nCreating users collection: ', createCollection(connect_to_database(), getUserDatabaseName()))
    #   if not checkCollectionExists(connect_to_database(), getAlertDatabaseName()):
    #       print('\nCreating alerts collection: ', createCollection(connect_to_database(), getAlertDatabaseName()))
    #   if not checkCollectionExists(connect_to_database(), getDemoDatabaseName()):
    #       print('\nCreating demo_requests collection: ', createCollection(connect_to_database(), getDemoDatabaseName()))
    # except Exception as e:
    #   print('\nERROR: Error creating collections: ', str(e))
    return render_template('index-new.html')

@app.route('/favicon.ico')
def favicon():
    """Serve the favicon.ico from the Assets directory"""
    print(f'Serving favicon-white.ico')
    return app.send_static_file('favicon-white.ico')

@app.route('/images/<path:imageName>')
def serve_image(imageName):
    """Serve images from the Assets directory"""
    return app.send_static_file(f'{imageName}')

## Front End Pages

@app.route('/user-manual')
def user_manual_page():
    """Serve the User Manual page"""
    # if 'user_id' in session:
    #     return redirect(url_for('home_page'))
    return render_template('user-manual.html')

@app.route('/login')
def login_page():
    """Serve the login page"""
    # if 'user_id' in session:
    #     return redirect(url_for('home_page'))
    return render_template('login-new.html')

@app.route('/home')
def home_page():
    """Serve the home page after login"""
    # if 'user_id' not in session:
    #     return redirect(url_for('login_page'))
    # userData = get_user_profile(session['user_id'])
    return render_template('home-new.html')

@app.route('/case-details')
def case_details_page():
    """Serve the case details page"""
    # if 'user_id' not in session:
    #     return redirect(url_for('login_page'))
    return render_template('case-details-new.html')

@app.route('/change-password')
def change_password_page():
    """Serve the change password page"""
    user_id = get_user_id()
    if not user_id:
        return redirect(url_for('login_page'))
    return render_template('change_password.html')

@app.route('/add-patent')
def add_patent_page():
    """Serve the add patent page"""
    user_id = get_user_id()
    if not user_id:
        return redirect(url_for('login_page'))
    return render_template('add-patent.html')

@app.route('/request-demo')
def request_demo_page():
    """Serve the request demo page"""
    return render_template('request-demo-new.html')
    return render_template('request-demo.html')

@app.route('/show-demo')
def show_demo_page():
  """Serve the show demo page"""
  return render_template('show-demo.html')

@app.route('/popups/<popupName>')
def show_popup(popupName):
  """Serve the popup page"""
  return render_template(f'popups/{popupName}.html')

@app.route('/analysis-page')
def analysis_page():
  """Serve the analysis page"""
  return render_template('analysis-results.html');

@app.route('/infringement-details')
def infringement_details_page():
  """Serve the infringement details page"""
  return render_template('infringement.html');


# API Endpoints
@app.route('/api/source-stats')
def get_source_stats():
  sources = Sources()
  """Get source stats"""
  return jsonify({
    'success': True,
    'source_stats': {
      'remaining_sources': len(sources.getRemainingSources()),
      'integrated_sources': len(sources.getIntegratedSourceTitles()),
      'covered_jurisdictions': len(sources.getCoveredJurisdictions())
    }
  })

@app.route('/api/create-demo-request', methods=['POST'])
def create_demo_request():
    """
    Create a demo request
    ---
    tags:
      - Demo Requests
    summary: Create a new demo request
    description: Submit a request for a personalized demonstration of the patent management platform
    consumes:
      - application/json
    produces:
      - application/json
    parameters:
      - in: body
        name: demo_request
        description: Demo request information
        required: true
        schema:
          $ref: '#/definitions/DemoRequest'
    responses:
      200:
        description: Demo request created successfully
        schema:
          $ref: '#/definitions/DemoRequestResponse'
      400:
        description: Invalid input data
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({
                'success': False,
                'message': 'No data provided'
            }), 400
        
        name = data.get('name')
        email = data.get('email')
        organization = data.get('organization')
        role = data.get('role')
        date = data.get('date')
        time = data.get('time')
        timezone = data.get('timezone')
        
        result = create_demo_request(name, email, organization, role, date, time, timezone)
        
        if result['success']:
            return jsonify(result)
        else:
            return jsonify(result), 400
            
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Error creating demo request: {str(e)}'
        }), 500

@app.route('/api/login', methods=['POST'])
def login():
    """
    Handle user login
    ---
    tags:
      - Authentication
    summary: Authenticate user and create session
    description: Validates user credentials and creates a session if successful
    consumes:
      - application/json
    produces:
      - application/json
    parameters:
      - in: body
        name: login_data
        description: User login credentials
        required: true
        schema:
          $ref: '#/definitions/LoginRequest'
    responses:
      200:
        description: Login successful
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            message:
              type: string
              example: "Login successful"
            redirect:
              type: string
              example: "/home"
      401:
        description: Invalid credentials
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    try:
        data = request.get_json()
        email = data.get('email')
        password = data.get('password')
        print(f'LOG: Login Request for {email}')
        
        result = login_user(email, password)
        print('LOG: Login result:', result)
        
        if result['success']:
            session['user_id'] = result['user_id']
            session['email'] = email
            return jsonify({
                'success': True,
                'message': 'Login successful',
                'redirect': '/home',
                'user_id': result['user_id']
            })
        else:
            return jsonify({
                'success': False,
                'message': result['message']
            }), 401
            
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Login error: {str(e)}'
        }), 500

@app.route('/api/logout', methods=['POST'])
def logout():
    """
    Handle user logout
    ---
    tags:
      - Authentication
    summary: Logout user and clear session
    description: Clears the user session and logs them out
    produces:
      - application/json
    responses:
      200:
        description: Logout successful
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            message:
              type: string
              example: "Logged out successfully"
            redirect:
              type: string
              example: "/"
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Logout')
    session.clear()
    return jsonify({
        'success': True,
        'message': 'Logged out successfully',
        'redirect': '/'
    })

def _normalize_analysis_status(status) -> str:
  return str(status or '').strip().lower()


def _is_active_scan_status(status) -> bool:
  """Analysis still in progress (started or one side finished)."""
  s = _normalize_analysis_status(status)
  if s in (
    'started',
    'pending',
    'processing',
    'running',
    'in_progress',
    'patent sources completed',
    'product sources completed',
  ):
    return True
  # Legacy "Failed during …" is terminal; plain in-progress phrasing is not.
  if s.startswith('failed') or s.startswith('error'):
    return False
  if 'sources completed' in s and s != 'completed':
    return True
  return False


def _is_analyzed_status(status) -> bool:
  return _normalize_analysis_status(status) == 'completed'


def _legal_status_shorthand(status) -> str:
  status = str(status or '')
  if 'Expired' in status:
    return 'expired'
  if 'Abandoned' in status:
    return 'abandoned'
  if 'Patented' in status:
    return 'patented'
  if '-' in status:
    return status.split('-', 1)[0].lower()
  if '_' in status:
    return status.split('_', 1)[0].lower()
  return status.strip().lower()


def _is_cleared_patent_status(status) -> bool:
  """Cleared card: expired / abandoned legal status (matches dashboard UI)."""
  return _legal_status_shorthand(status) in ('expired', 'abandoned')


@app.route('/api/stats')
def get_case_stats():
  user_id = get_user_id()
  returnStats = {
    'activeScans': 0,
    'patentsAnalyzed': 0,
    'highRiskMatches': 0,
    'mediumRiskMatches': 0,
    'lowRiskMatches': 0,
    'clearedPatents': 0
  }
  if not user_id:
    print('TEST: My Cases - Not authenticated')
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401
  try:
    cases = get_case_related_to_user(user_id)
    for case in cases:
      analysis_status = case.get('infringement_analysis_status') or case.get('infringement_analysis_flag') or ''

      # Risk counts (high threshold >= 0.8)
      infringement_percentage = calculate_average_infringement_percentage(case)
      risk_level = get_risk_level(infringement_percentage)
      if risk_level == 'high':
        returnStats['highRiskMatches'] += 1
      elif risk_level == 'medium':
        returnStats['mediumRiskMatches'] += 1
      else:
        returnStats['lowRiskMatches'] += 1

      # Active: analysis in progress (Started / one-side Sources Completed / legacy running)
      if _is_active_scan_status(analysis_status):
        returnStats['activeScans'] += 1

      # Analyzed: overall analysis Completed
      if _is_analyzed_status(analysis_status):
        returnStats['patentsAnalyzed'] += 1

      # Cleared: expired / abandoned patent legal status
      if _is_cleared_patent_status(case.get('status') or case.get('current_status') or ''):
        returnStats['clearedPatents'] += 1
    return returnStats
  except Exception as e:
    print(f'Error getting case stats: {str(e)}')
    return jsonify({'success': False, 'message': f'Error getting case stats: {str(e)}'}), 500

@app.route('/api/all-cases')
def all_cases():
    # if 'user_id' not in session:
    #     print('TEST: My Cases - Not authenticated')
    #     return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    # user_id = session['user_id']
    # print(f'LOG: {user_id} Get My Cases')
    page = request.args.get('page', 1, type=int)
    try:
        results = get_all_cases(page=page, paginated=True)
        cases = results.get('items', [])
        ids = [case.get('_id') for case in cases]
        print(f'LOG: All Cases({len(cases)}): {ids}')
        return jsonify({
            'success': True,
            'items': cases,
            'pagination': results.get('pagination', {})
        })
    except Exception as e:
        print('Error fetching cases: ', str(e))
        return jsonify({
            'success': False,
            'message': f'Error fetching cases: {str(e)}'
        }), 500

@app.route('/api/my-cases')
def my_cases():
    """
    Get user's cases
    ---
    tags:
      - Cases
    summary: Retrieve cases assigned to the current user
    description: Returns all cases assigned to the authenticated user
    produces:
      - application/json
    security:
      - session: []
    responses:
      200:
        description: Cases retrieved successfully
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            cases:
              type: array
              items:
                $ref: '#/definitions/Case'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
      print('TEST: My Cases - Not authenticated')
      return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Get My Cases')
    page = request.args.get('page', 1, type=int)
    folder_id = (request.args.get('folder_id') or '').strip() or None
    try:
        print('User ID: ', user_id, 'folder_id:', folder_id)
        results = get_case_related_to_user(
            user_id, page=page, paginated=True, folder_id=folder_id
        )
        return jsonify({
            'success': True,
            'items': results.get('items', []),
            'pagination': results.get('pagination', {}),
            'folder_id': folder_id,
        })
    except Exception as e:
        print('Error fetching cases: ', str(e))
        return jsonify({
            'success': False,
            'message': f'Error fetching cases: {str(e)}'
        }), 500

@app.route('/api/open-cases')
def open_cases():
    """
    Get open cases
    ---
    tags:
      - Cases
    summary: Retrieve all open cases
    description: Returns all cases that are currently open (not completed or cancelled)
    produces:
      - application/json
    responses:
      200:
        description: Open cases retrieved successfully
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            cases:
              type: array
              items:
                $ref: '#/definitions/Case'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Get Open Cases')
    page = request.args.get('page', 1, type=int)
    try:
        results = get_open_cases(page=page, paginated=True)
        return jsonify({
            'success': True,
            'items': results.get('items', []),
            'pagination': results.get('pagination', {})
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Error fetching open cases: {str(e)}'
        }), 500

@app.route('/api/profile')
def profile():
    """
    Get user profile
    ---
    tags:
      - Profile
    summary: Retrieve current user's profile information
    description: Returns the profile information for the authenticated user
    produces:
      - application/json
    security:
      - session: []
    responses:
      200:
        description: Profile retrieved successfully
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            profile:
              $ref: '#/definitions/UserProfile'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    
    print(f'LOG: {user_id} Get Profile Data')
    try:
        profile_data = get_user_profile(user_id)
        fetching_patents = profile_data.get('fetching_patents', [])
        for patent_id in fetching_patents:
          thread_name = f'{patent_id}-{user_id}'
          status, status_message = check_thread_status(thread_name)
          if not status:
            remove_patent_from_fetching_list(user_id, patent_id)
            if 'not found' in status_message.lower():
              set_patent_to_error_list(user_id, patent_id, status_message)
        print(f'LOG: Profile Data {user_id}: {profile_data}')
        return jsonify({
            'success': True,
            'profile': profile_data
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Error fetching profile: {str(e)}'
        }), 500

@app.route('/api/cases/<case_id>', methods=['GET'])
def get_case_details(case_id):
    """
    Get detailed information about a specific case
    ---
    tags:
      - Cases
    summary: Retrieve detailed information about a specific case
    description: Returns comprehensive details about a case by its ID
    produces:
      - application/json
    security:
      - session: []
    parameters:
      - name: case_id
        in: path
        type: string
        required: true
        description: The unique identifier of the case
        example: "case_001"
    responses:
      200:
        description: Case details retrieved successfully
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            case:
              $ref: '#/definitions/Case'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      404:
        description: Case not found
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    
    print(f'LOG: {user_id} Get Case Details: {case_id}')
    try:
        case_data = get_case_by_id(case_id)
        if case_data:
            return jsonify({
                'success': True,
                'case': case_data
            })
        else:
            return jsonify({
                'success': False,
                'message': 'Case not found'
            }), 404
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Error fetching case details: {str(e)}'
        }), 500

@app.route('/api/cases/<case_id>', methods=['POST'])
def update_case_details(case_id):
    """
    Update details of a specific case
    ---
    tags:
      - Cases
    summary: Update case details
    description: Updates fields of a case (not just status)
    consumes:
      - application/json
    produces:
      - application/json
    security:
      - session: []
    parameters:
      - name: case_id
        in: path
        type: string
        required: true
        description: The unique identifier of the case
        example: "case_001"
      - in: body
        name: update_data
        description: Case detail update information
        required: true
        schema:
          $ref: '#/definitions/CaseUpdateRequest'
    responses:
      200:
        description: Case details updated successfully
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            message:
              type: string
              example: "Case details updated"
            updated_case:
              $ref: '#/definitions/Case'
      400:
        description: Invalid input data
        schema:
          $ref: '#/definitions/ErrorResponse'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      404:
        description: Case not found
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Update Case Details: {case_id}')
    try:
        update_data = request.get_json()
        if not update_data:
            return jsonify({'success': False, 'message': 'No update data provided'}), 400

        # Assume update_case is a function that updates the case and returns the updated case or None if not found
        update_data['last_updated'] = dt.now()
        result = update_case(case_id, update_data)
        if result.get('success'):
            updated_case = get_case_by_id(case_id)
            print('\nLOG: Case updated for update_case(', case_id, '): ', updated_case)
            return jsonify({
                'success': True,
                'message': 'Case details updated',
                'updated_case': updated_case
            })
        else:
            print('\nERROR: Case not found for update_case: ', case_id)
            return jsonify({'success': False, 'message': 'Case not found'}), 404
    except Exception as e:
        return jsonify({'success': False, 'message': f'Error updating case details: {str(e)}'}), 500

@app.route('/api/cases/<case_id>/update-status', methods=['POST'])
def update_case_status(case_id):
    """
    Update the status of a specific case
    ---
    tags:
      - Cases
    summary: Update case information
    description: Updates various fields of a case including status, priority, assignment, etc.
    consumes:
      - application/json
    produces:
      - application/json
    security:
      - session: []
    parameters:
      - name: case_id
        in: path
        type: string
        required: true
        description: The unique identifier of the case
        example: "case_001"
      - in: body
        name: update_data
        description: Case update information
        required: true
        schema:
          $ref: '#/definitions/CaseUpdateRequest'
    responses:
      200:
        description: Case updated successfully
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            message:
              type: string
              example: "Status updated"
            updated_case:
              $ref: '#/definitions/Case'
      400:
        description: Invalid input data
        schema:
          $ref: '#/definitions/ErrorResponse'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      404:
        description: Case not found
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Update Case Status: {case_id}')
    try:
        update_data = request.get_json()
        if not update_data or not isinstance(update_data, dict):
            return jsonify({'success': False, 'message': 'Invalid input data'}), 400

        update_data['last_updated'] = dt.now()
        result = update_case(case_id, update_data)
        if result.get('success'):
            updated_case = get_case_by_id(case_id)
            return jsonify({'success': True, 'message': result.get('message', 'Status updated'), 'updated_case': updated_case})
        else:
            return jsonify({'success': False, 'message': result.get('message', 'Failed to update status')}), 404
    except Exception as e:
        return jsonify({'success': False, 'message': f'Error updating case status: {str(e)}'}), 500

@app.route('/api/cases/<case_id>/patents')
def get_case_patents(case_id):
    """
    Get related patents for a specific case
    ---
    tags:
      - Patents
    summary: Retrieve patents related to a specific case
    description: Returns all patents that are related to the specified case
    produces:
      - application/json
    security:
      - session: []
    parameters:
      - name: case_id
        in: path
        type: string
        required: true
        description: The unique identifier of the case
        example: "case_001"
    responses:
      200:
        description: Related patents retrieved successfully
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            patents:
              type: array
              items:
                $ref: '#/definitions/Patent'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Get Case Patents: {case_id}')
    try:
        patents = get_case_related_patents(case_id)
        return jsonify({
            'success': True,
            'patents': patents
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Error fetching related patents: {str(e)}'
        }), 500

@app.route('/api/verify-password', methods=['POST'])
def api_verify_password():
    """
    Verify if the entered password matches the user's current password
    ---
    tags:
      - Profile
    summary: Verify current password
    description: Validates if the provided password matches the user's current password
    consumes:
      - application/json
    produces:
      - application/json
    security:
      - session: []
    parameters:
      - in: body
        name: password_data
        description: Password to verify
        required: true
        schema:
          $ref: '#/definitions/PasswordVerifyRequest'
    responses:
      200:
        description: Password verification result
        schema:
          type: object
          properties:
            success:
              type: boolean
              example: true
            valid:
              type: boolean
              example: true
      400:
        description: Password is required
        schema:
          $ref: '#/definitions/ErrorResponse'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Verify User Password')
    try:
        data = request.get_json()
        entered_password = data.get('password')

        if entered_password is None:
            return jsonify({'success': False, 'message': 'Password is required'}), 400

        is_valid = verify_password(user_id, entered_password)
        return jsonify({'success': True, 'valid': is_valid})
    except Exception as e:
        return jsonify({'success': False, 'message': f'Error verifying password: {str(e)}'}), 500

@app.route('/api/change-password', methods=['POST'])
def api_change_password():
    """
    Change the user's password
    ---
    tags:
      - Profile
    summary: Change user password
    description: Updates the authenticated user's password
    consumes:
      - application/json
    produces:
      - application/json
    security:
      - session: []
    parameters:
      - in: body
        name: password_data
        description: New password information
        required: true
        schema:
          $ref: '#/definitions/PasswordChangeRequest'
    responses:
      200:
        description: Password changed successfully
        schema:
          $ref: '#/definitions/SuccessResponse'
      400:
        description: Invalid input or password requirements not met
        schema:
          $ref: '#/definitions/ErrorResponse'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Change User Password')
    try:
        data = request.get_json()
        new_password = data.get('new_password')

        if not new_password:
            return jsonify({'success': False, 'message': 'New password is required'}), 400

        result = change_password(user_id, new_password)
        if result.get('success'):
            return jsonify({'success': True, 'message': result.get('message')})
        else:
            return jsonify({'success': False, 'message': result.get('message')}), 400
    except Exception as e:
        return jsonify({'success': False, 'message': f'Error changing password: {str(e)}'}), 500
  
# Create User
@app.route('/api/create-attorney', methods=['POST'])
def api_create_attorney():
  try:
    data = request.get_json()
    if not data:
      return jsonify({'success': False, 'message': 'No data provided'}), 400
    if not data.get('email'):
      return jsonify({'success': False, 'message': 'Email is required'}), 400
    if not data.get('password'):
      return jsonify({'success': False, 'message': 'Password is required'}), 400
    if not data.get('full_name'):
      return jsonify({'success': False, 'message': 'Name is required'}), 400
    
    data['created_date'] = dt.now().strftime('%Y-%m-%d')
    data['role'] = 'attorney'

    if does_user_exist(data.get('email')):
      return jsonify({'success': False, 'message': 'Email already in use'}), 400

    print(f'Create Attorney Data: {json.dumps(data, indent=4)}')
    return jsonify(create_user(data))
  except Exception as e:
    return jsonify({
      'success': False, 
      'message': f'Error creating attorney: {str(e)}'
      }), 500

@app.route('/api/update-attorney', methods=['POST'])
def api_update_attorney():
  """
  Update an attorney's information
  ---
  tags:
    - Attorneys
  summary: Update attorney information
  description: Updates the information of an attorney
  consumes:
    - application/json
  produces:
    - application/json
  security:
    - session: []
  parameters:
    - in: body
      name: attorney_data
      description: Attorney information
      required: true
    responses:
      200:
        description: Attorney updated successfully
    returns structure:
      {
        'success': True,
        'message': 'User updated successfully',
        'user_id': 'user_id'
      }
  """
  try:
    data = request.get_json()
    if not data:
      return jsonify({'success': False, 'message': 'No data provided'}), 400
    if not data.get('_id'):
      return jsonify({'success': False, 'message': 'Attorney ID is required'}), 400
    if not data.get('email'):
      return jsonify({'success': False, 'message': 'Email is required'}), 400
    if not data.get('full_name'):
      return jsonify({'success': False, 'message': 'Name is required'}), 400

    user_id = get_user_id()
    if not user_id:
      return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    data['updated_date'] = dt.now().strftime('%Y-%m-%d')
    data['role'] = 'attorney'

    existing_user = get_user_profile(user_id, show_password=True)
    if not existing_user:
      return jsonify({'success': False, 'message': 'Attorney not found'}), 404

    return jsonify(update_user(data, user_id))
  except Exception as e:
    return jsonify({'success': False, 'message': f'Error updating attorney: {str(e)}'}), 500

@app.route('/api/update-password', methods=['POST'])
def api_update_password():
  try:
    print(f'LOG: Update Password Request Initiated')
    data = request.get_json()
    print(f'LOG: Update Password Data: {json.dumps(data, indent=4)}')
    if not data:
      return jsonify({'success': False, 'message': 'No data provided'}), 400
    if not data.get('password'):
      return jsonify({'success': False, 'message': 'Password is required'}), 400
    if data.get('password') == 'null':
      return jsonify({'success': False, 'message': 'Password is invalid/null'}), 400
    if not data.get('old_password'):
      return jsonify({'success': False, 'message': 'Old Password is required'}), 400
    if data.get('old_password') == 'null':
      return jsonify({'success': False, 'message': 'Old Password is invalid/null'}), 400
    if not data.get('user_id'):
      return jsonify({'success': False, 'message': 'User ID is required'}), 400

    verified = verify_password(data.get('user_id'), data.get('old_password'))
    if verified is True:
      result = change_password(data.get('user_id'), data.get('password'))
      if result.get('success'):
        return jsonify({'success': True, 'message': result.get('message')})
      else:
        return jsonify({'success': False, 'message': result.get('message')}), 400
    else:
      return jsonify({'success': False, 'message': 'Invalid password'}), 400

  except Exception as e:
    return jsonify({'success': False, 'message': f'Error verifying password: {str(e)}'}), 500

@app.route('/api/add-patent', methods=['POST'])
def add_patent():
    """
    Add a new patent (legacy endpoint)
    ---
    tags:
      - Patents
    summary: Add a new patent (deprecated)
    description: |
      Legacy endpoint for adding patents. Consider using /api/create-patent instead.
      Adds a new patent to the database.
    consumes:
      - application/json
    produces:
      - application/json
    security:
      - session: []
    parameters:
      - in: body
        name: patent_data
        description: Patent information
        required: true
        schema:
          $ref: '#/definitions/PatentCreateRequest'
    responses:
      200:
        description: Patent added successfully
        schema:
          $ref: '#/definitions/PatentResponse'
      400:
        description: Bad request - invalid data
        schema:
          $ref: '#/definitions/ErrorResponse'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Add New Patent: {request.get_json()}')
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'message': 'No data provided'}), 400

        data['created_by'] = user_id
        data['created_date'] = dt.now().strftime('%Y-%m-%d')
        current_id = data.get('_id')
        if current_id is None:
          data['_id'] = f"local_{str(uuid.uuid4())[:8]}"
        if 'local_' not in current_id:
          data['_id'] = f"local_{current_id}"
        result = create_patent(data)
        if result.get('success'):
            return jsonify(result)
        else:
            return jsonify(result), 400
    except Exception as e:
        return jsonify({'success': False, 'message': f'Error adding patent: {str(e)}'}), 500

@app.route('/api/update-patent', methods=['POST'])
def update_patent():
  try:
    data = request.get_json()
    if not data:
      return jsonify({'success': False, 'message': 'No data provided'}), 400
    if not data.get('_id'):
      return jsonify({'success': False, 'message': 'Patent ID is required'}), 400
    
    data['last_updated'] = dt.now()
    return jsonify(update_case(data.get('_id'), data))
  except Exception as e:
    return jsonify({'success': False, 'message': f'Error updating patent: {str(e)}'}), 500

@app.route('/api/upload-file-to-local-storage/<case_id>', methods=['POST'])
def upload_file_to_local_storage(case_id):
    """
    Upload a file to local storage and return its URL
    ---
    tags:
      - Files
    summary: Upload file to local storage
    description: |
      Saves the uploaded file to 'documentFiles' folder and returns its URL. 
      The file is automatically added to the case's documents list.
    consumes:
      - multipart/form-data
    produces:
      - application/json
    security:
      - session: []
    parameters:
      - name: case_id
        in: path
        type: string
        required: true
        description: The unique identifier of the case
        example: "case_001"
      - in: formData
        name: file
        type: file
        required: true
        description: The file to upload (PDF, XML, or other document formats)
    responses:
      200:
        description: File uploaded successfully
        schema:
          $ref: '#/definitions/FileUploadResponse'
      400:
        description: Bad request - no file provided or invalid case ID
        schema:
          $ref: '#/definitions/ErrorResponse'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error during file upload
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    # Check authentication
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401

    caseData = get_case_by_id(case_id)
    if caseData is None:
        return jsonify({'success': False, 'message': 'Case not found'}), 404
    documents = caseData.get('documents', [])

    # Check file in request
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': 'No file part in the request'}), 400

    file_as_blob = request.files['file'].read()
    sizeFlag = is_blob_under_12mb(file_as_blob)
    if not sizeFlag:
        return jsonify({'success': False, 'message': 'File is too large. Maximum size is 12MB'}), 400

    file_type = request.files['file'].content_type
    if file_type not in ['application/pdf', 'application/xml']:
        return jsonify({'success': False, 'message': 'Invalid file type. Only PDF and XML are allowed'}), 400
      
    file_name = request.files['file'].filename
    file = request.files['file']

    newEntryData = {
      'file_name': file_name,
      'file_type': file_type,
      'file_size': len(file_as_blob),
      'created_at': dt.now().isoformat(),
      'created_by': user_id,
      'case_id': case_id,
      'file_content': file_as_blob,
    }

    try:
      created_document = createDocument(newEntryData)
      newEntryData.pop('file_content')
      if created_document.get('success', False)==False:
        return jsonify({
          'success': False, 
          'message': created_document,
          'newEntryData': newEntryData
          }), 400
      document_id = created_document.get('document_id')
      document_url = f'document/{document_id}'
      documentEntry = {
        'url': document_url,
        'source': 'local'
      }
      newEntryData['document_created_response'] = created_document
      newEntryData['update_case_entry'] = documentEntry
      documents.append(documentEntry)
      updateData = {
        'documents': documents, 
        'last_updated': dt.now()
      }
      if len(documents) > 1:
        updateResult = update_case_documents(case_id, updateData)
      else:
        updateResult = update_case(case_id, updateData)
      newEntryData['update_case_result'] = updateResult
      if updateResult.get('success', False)==False:
        return jsonify({
          'success': False, 
          'message': 'Unable to update document id to case entry',
          'newEntryData': newEntryData
          }), 400
      return jsonify({
        'success': True,
        'message': 'File uploaded successfully',
        'document_id': document_id,
        'document_url': document_url
      })
    except Exception as e:
      print(f'LOG: Error uploading file: {str(e)}')
      newEntryData.pop('file_content')
      newEntryData['file_size_under12Mb'] = sizeFlag
      return jsonify({
        'success': False, 
        'message': f'Failed to upload file: {str(e)}',
        'newEntryData': newEntryData
        }), 500

@app.route('/api/alerts', methods=['GET'])
def get_all_alerts():
    """
    Get all alerts in the system
    ---
    tags:
      - Alerts
    summary: Get all alerts
    description: Returns all alerts in the system (admin/global view)
    produces:
      - application/json
    security:
      - session: []
    responses:
      200:
        description: Alerts retrieved successfully
        schema:
          $ref: '#/definitions/AlertsResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Get All Alerts')

    page = request.args.get('page', 1, type=int)
    try:
        results = get_alerts(page=page)
        return jsonify({
            'success': True,
            'items': results.get('items', []),
            'pagination': results.get('pagination', {})
        })
    except Exception as e:
        return jsonify({'success': False, 'message': f'Error getting all alerts: {str(e)}'}), 500

@app.route('/api/alerts/', methods=['GET'])
def get_user_alerts():
    """
    Get alerts for the current user
    ---
    tags:
      - Alerts
    summary: Get user-specific alerts with similarity analysis
    description: |
      Returns all alerts related to the authenticated user. Each alert includes similarity 
      analysis showing which of the user's cases are most similar to the alert-triggering case.
    produces:
      - application/json
    security:
      - session: []
    responses:
      200:
        description: User alerts retrieved successfully
        schema:
          $ref: '#/definitions/AlertsResponse'
      401:
        description: Not authenticated
        schema:
          $ref: '#/definitions/ErrorResponse'
      500:
        description: Server error
        schema:
          $ref: '#/definitions/ErrorResponse'
    """
    user_id = get_user_id()
    if not user_id:
        return jsonify({'success': False, 'message': 'Not authenticated'}), 401
    print(f'LOG: {user_id} Get User Alerts')
    page = request.args.get('page', 1, type=int)
    try:
        results = get_alerts_for_user(user_id, page=page)
        return jsonify({
            'success': True,
            'items': results.get('items', []),
            'pagination': results.get('pagination', {})
        })
    except Exception as e:
        return jsonify({'success': False, 'message': f'Error getting all alerts: {str(e)}'}), 500

@app.route('/api/trigger-similarity-analysis', methods=['POST'])
def trigger_similarity_analysis():
  """
  Trigger a similarity analysis for a specific case
  ---
  tags:
    - Similarity Analysis
  summary: Run similarity analysis for a specific case
  description: |
    Triggers a keyword-based similarity analysis for a given case. If no keywords are provided in the request, it will attempt to use the keywords from the case itself. 
    Retrieves similar USPTO documents and references using the keywords, generates and updates reports for the case, and creates an alert for the triggering user.
  consumes:
    - application/json
  produces:
    - application/json
  security:
    - session: []
  parameters:
    - in: body
      name: analysis_request
      description: Similarity analysis request data
      required: true
      schema:
        $ref: '#/definitions/SimilarityAnalysisRequest'
  responses:
    200:
      description: Similarity analysis completed and alert created successfully
      schema:
        $ref: '#/definitions/SimilarityAnalysisResponse'
    400:
      description: Bad request - missing user ID, data, or keywords
      schema:
        $ref: '#/definitions/ErrorResponse'
    500:
      description: Internal server error during similarity analysis
      schema:
        $ref: '#/definitions/ErrorResponse'
  """
  user_id = get_user_id()
  if not user_id:
      return jsonify({'success': False, 'message': 'Not authenticated'}), 401
  print(f'LOG: {user_id} Trigger Similarity Analysis')
  try:
    data = request.get_json()
    print('TEST: trigger_similarity_analysis data: ', json.dumps(data, indent=4))
    if data is None:
      return jsonify({'success': False, 'message': 'No data provided'}), 400
    case_id = data.get('case_id', None)
    keywords = data.get('keywords', [])

    if (case_id is None) or (case_id == ''):
      return jsonify({'success': False, 'message': 'Case ID is required'}), 400
    if keywords is None:
      return jsonify({'success': False, 'message': 'Keywords are required'}), 400
      
    # Try to get keywords from local case data if not provided
    if (keywords is None) or (len(keywords) == 0):
      print('No keywords provided')
      case_data = get_case_by_id(case_id)
      if case_data is not None:
        keywords_from_case = case_data.get('keywords', [])
        if (keywords_from_case is None) or (len(keywords_from_case) == 0):
          return jsonify({'success': False, 'message': 'No keywords provided'}), 400
        keywords = keywords_from_case
    # Get similar documents from USPTO
    similarUsptoDocuments = getKeywordDocumentsUSPTO(keywords, load_to_database=False)    # Similar documents normalized, processed and with references & embeddings
    print('similarUsptoDocuments sample: ', json.dumps(similarUsptoDocuments[0], indent=4))
    if (similarUsptoDocuments is None) or (len(similarUsptoDocuments) == 0):
      return jsonify({'success': False, 'message': 'No similar documents found'}), 400
    # Get references as normalized list from similar documents
    references = getReferenceFromNormalizedList(similarUsptoDocuments, case_id)
    print('References calculated')
    if (references is None) or (len(references) == 0):
      return jsonify({'success': False, 'message': 'No references found'}), 400
    # Generate reports for the case
    fullReport, summaryReport = generateReports(case_id)
    case_data = get_case_by_id(case_id)
    case_data['report'] = fullReport
    case_data['summary'] = summaryReport
    case_data['last_updated'] = dt.now()
    update_case(case_id, case_data)
    
    newAlertId = create_alert(user_id, case_id, references)
    add_to_alerts(
        triggered_by=user_id, 
        triggered_at=dt.utcnow().isoformat(), 
        alert_users=[user_id], 
        title='HETEROJUNCTION BIPOLAR TRANSISTOR', 
        description='Patent Expired Due to NonPayment of Maintenance Fees Under 37 CFR 1.362')
    print('New Alert ID:', newAlertId)
    return jsonify({'success': True, 'message': 'Similarity analysis completed', 'alert_id': newAlertId}), 200
  except Exception as e:
    print(f'Error triggering similarity analysis: {str(e)}')
    return jsonify({'success': False, 'message': f'Error triggering similarity analysis: {str(e)}'}), 500

@app.route('/api/case-keywords', methods=['POST'])
def get_case_keywords():
  """
  Extract keywords from a document or case information
  ---
  tags:
    - Similarity Analysis
  summary: Extract keywords from document or case data
  description: |
    Extracts keywords from a document URL, or from title/description if no URL is provided.
    Supports both USPTO documents (requires API key) and local documents.
    Uses online (OpenAI) or offline (TF-IDF) keyword extraction methods.
  consumes:
    - application/json
  produces:
    - application/json
  parameters:
    - in: body
      name: keyword_request
      description: Document or case information for keyword extraction
      required: true
      schema:
        $ref: '#/definitions/CaseKeywordsRequest'
  responses:
    200:
      description: Keywords extracted successfully
      schema:
        $ref: '#/definitions/KeywordsResponse'
    400:
      description: Bad request - missing document URL or title/description, or no keywords found
      schema:
        $ref: '#/definitions/ErrorResponse'
    500:
      description: Server error during keyword extraction
      schema:
        $ref: '#/definitions/ErrorResponse'
  """
  headers = None
  data = request.get_json()
  document_url = data.get('document_url')
  title = data.get('title')
  description = data.get('description')
  source = data.get('source')
  if source == 'uspto':
    headers = {"X-API-KEY": getEnvKey('uspto')}
  content = None
  if document_url is not None:
    content = readDocumentFromUrl(document_url, headers=headers)
    if title is not None:
      content = title + '. ' + content + '.'
    if description is not None:
      content = content + '. ' + description + '.'
  elif title is not None and description is not None:
    content = title + '. ' + description + '.'
  else:
    return jsonify({'success': False, 'message': 'No document URL or title/description provided'}), 400
  
  if content is None:
    return jsonify({'success': False, 'message': 'Failed to read document'}), 400
  else:
    keywords = getKeywordsFromContent(content)
    if (keywords is None) or len(keywords) == 0:
      return jsonify({'success': False, 'message': 'No keywords found. The document may be empty or might contain only stop words.'}), 400
    return jsonify({'success': True, 'keywords': keywords})

@app.route('/api/create-patent', methods=['POST'])
def api_create_patent():
  try:
    # Check if the user is authenticated
    user_id = get_user_id()
    if not user_id:
      return jsonify({
        'success': False, 
        'message': 'User ID is required'
        }), 400

    # Check if the data is provided
    data = request.get_json()
    if not data:
      return jsonify({
        'success': False, 
        'message': 'No data provided'
        }), 400
    print(f'Create Patent Data by {user_id}: {json.dumps(data, indent=4)}')
    # patent_data = data.get('patent_data')

    # Check if the patent already exists
    patent_id = data.get('_id', None)
    if patent_id is not None:
      patent_data = get_case_by_id(patent_id)
      if patent_data is not None:
        return jsonify({'success': False, 'message': 'Patent already exists'}), 400

    data['created_by'] = user_id
    data['created_date'] = dt.now().strftime('%Y-%m-%d')
    created_patent = create_case(data)
    if 'DocumentCreationError' in created_patent['case_id']:
      return jsonify({'success': False, 'message': created_patent['case_id']}), 400
    print('\nLOG: Created Patent: ', created_patent, '\n')
    
    returnVal = {
      'success': True, 
      'message': 'Patent created successfully', 
      'case_id': created_patent['case_id'],
      'case_data': data
      }
    return jsonify(returnVal), 200
  except Exception as e:
    print(f'Error creating patent: {str(e)}')
    return jsonify({
      'success': False, 
      'message': f'Error creating patent: {str(e)}'
      }), 500

@app.route('/api/fetch-patent-from-uspto', methods=['POST'])
def fetch_patent_from_uspto():
  """
  Fetch a patent from the US Patent Office and create a case
  ---
  tags:
    - Patents
  summary: Fetch patent from USPTO
  description: |
    Fetches patent data from the US Patent and Trademark Office (USPTO) using the provided patent ID.
    The patent data is then normalized and automatically created as a case in the system.
    The case will be monitored for similarity analysis.
  consumes:
    - application/json
  produces:
    - application/json
  security:
    - session: []
  parameters:
    - in: body
      name: patent_request
      description: Patent ID to fetch from USPTO
      required: true
      schema:
        type: object
        required:
          - patentId
        properties:
          patentId:
            type: string
            description: The USPTO patent number/ID to fetch
            example: "US12345678"
  responses:
    200:
      description: Patent fetched successfully and case created
      schema:
        type: object
        properties:
          success:
            type: boolean
            example: true
          message:
            type: string
            example: "Patent has been fetched successfully. This case is now being monitored for similarity."
          case_id:
            type: string
            description: The ID of the created case
            example: "case_12345"
    400:
      description: Bad request - missing or invalid patent ID, or failed to fetch/normalize patent data
      schema:
        type: object
        properties:
          success:
            type: boolean
            example: false
          message:
            type: string
            example: "Patent ID is required"
    500:
      description: Internal server error during patent data processing
      schema:
        type: object
        properties:
          success:
            type: boolean
            example: false
          message:
            type: string
            example: "Error normalizing patent data: [error details]"
  """
  user_id = get_user_id()
  if not user_id:
    print('\nUser ID is not in session')
    return jsonify({'success': False, 'message': 'User ID is not in session'}), 400
  print(f'LOG: {user_id} Import Patent from USPTO')
  
  data = request.get_json()
  if data is None:
    print('\nNo Data provided')
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'patentId' not in data.keys():
    print('\nPatent ID is not Provided')
    return jsonify({'success': False, 'message': 'Patent ID is not provided'}), 400
  patent_id = data.get('patentId')
  if patent_id is None or patent_id == '':
    print('\nPatent ID is not valid')
    return jsonify({'success': False, 'message': 'Patent ID is not valid'}), 400

  # Check if the patent already exists
  if caseAlreadyExists(patent_id, user_id):
    return jsonify({'success': False, 'message': 'Patent already exists in your portfolio'}), 400
  
  user_data = get_user_profile(user_id, show_password=False) 
  fetching_patents = user_data.get('fetching_patents', [])
  patent_id = str(patent_id).strip().upper()
  if patent_id in fetching_patents:
    return jsonify({
        'success': False,
        'message': f'Patent ID {patent_id} is already being fetched by this user.',
        'case_id': patent_id
    }), 409

  print(f'\nFetching patent of ID {patent_id} from USPTO (key: {getEnvKey("uspto")}): {json.dumps(data, indent=4)}')

  update_user_fetching_patents(
    user_id=user_id, 
    fetching_patents=[patent_id], 
    error_patents=[], 
    replace=True
    )
  thread = threading.Thread(
    target=fetchById,
    name=f'{patent_id}-{user_id}',
    args=(app, patent_id, user_id),
    daemon=True,
  )
  thread.start()
  responseBody = {
    'success': True, 
    'message': 'Patent data import started', 
    'case_id': patent_id
  }
  return jsonify(responseBody), 200

@app.route('/api/check-fetching-thread-status/<patent_id>', methods=['GET'])
def check_fetching_thread_status(patent_id):
  user_id = get_user_id()
  if not user_id:
    print('\nUser ID is not in session')
    return jsonify({'success': False, 'message': 'User ID is not in session'}), 400
  print(f'LOG: {user_id} Checking Fetching Thread Status for Patent: {patent_id}')

  status, message = check_thread_status(f'{patent_id}-{user_id}')
  status_code = 200 if status else 400
  return jsonify({'success': status, 'message': message}), status_code
  
@app.route('/api/bulk-fetch', methods=['POST'])
def bulk_fetch():
  """
  Bulk import patents from an uploaded Excel or CSV file
  ---
  tags:
    - Patents
  summary: Bulk fetch patents from file
  description: |
    Accepts a multipart file upload containing patent records and starts background
    import for each row. The file must be `.csv`, `.xlsx`, or `.xls` and the first
    two columns must be `patent_id` and `title` (case-insensitive). Additional
    columns are ignored.

    Each row is processed asynchronously via `fetchById`, which tries USPTO first,
    then Google Patents, then Free Patents Online. On acceptance, the user's
    `fetching_patents` list is replaced with all queued patent IDs so the client
    can poll profile progress.

    Returns 202 immediately after validation; import continues in background threads.
  consumes:
    - multipart/form-data
  produces:
    - application/json
  security:
    - session: []
  parameters:
    - in: formData
      name: file
      type: file
      required: true
      description: |
        Excel or CSV file with required headers `patent_id`, `title` in the first
        two columns. Example row: US12345678, Example Patent Title
  responses:
    202:
      description: File validated and batch processing started
      schema:
        type: object
        properties:
          success:
            type: boolean
            example: true
          message:
            type: string
            example: "Batch processing started successfully"
    400:
      description: |
        Bad request — not authenticated, missing/empty file, invalid file type,
        unreadable file, or headers do not start with patent_id and title
      schema:
        type: object
        properties:
          success:
            type: boolean
            example: false
          message:
            type: string
            example: "File headers must start with ['patent_id', 'title']"
  """
  # Check User ID
  user_id = get_user_id()
  if not user_id:
    print('\nUser ID is not in session')
    return jsonify({'success': False, 'message': 'User ID is not in session'}), 400
  print(f'LOG: {user_id} bulk fetch upload')

  # Check Excel/CSV File Exists
  if 'file' not in request.files:
    print('\nNo File provided')
    return jsonify({'success': False, 'message': 'No file provided'}), 400

  file = request.files['file']
  fileBytes = file.read()
  # Check file is not empty and filename is valid
  if file.filename == '' or not file:
    print('\nNo File selected')
    return jsonify({'success': False, 'message': 'No file selected'}), 400
  if not fileBytes:
    print('\nFile is empty')
    return jsonify({'success': False, 'message': 'File is empty'}), 400
  # Check file type is Excel/CSV
  allowed = False
  if file.filename.lower().endswith('.xlsx') or file.filename.lower().endswith('.csv') or file.filename.lower().endswith('.xls'):
    allowed = True
  if not allowed:
    print('\nInvalid file type')
    return jsonify({'success': False, 'message': 'Invalid file type'}), 400
  
  # Read file and check headers
  titles_in_order = ['patent_id', 'title']
  filename_lower = file.filename.lower()
  try:
    if filename_lower.endswith('.csv'):
      df = pd.read_csv(io.BytesIO(fileBytes))
    else:
      df = pd.read_excel(io.BytesIO(fileBytes))
  except Exception as e:
    print(f"\nError reading file: {e}")
    return jsonify({'success': False, 'message': f'Failed to read file: {e}'}), 400

  if df.shape[1] < 2:
    print('\nFile does not have at least two columns')
    return jsonify({'success': False, 'message': 'File does not have required headers'}), 400

  actual_headers = list(df.columns)
  if actual_headers[0].strip().lower() != titles_in_order[0].strip().lower() \
      or actual_headers[1].strip().lower() != titles_in_order[1].strip().lower():
    print('\nFile headers do not match required order')
    return jsonify({'success': False, 'message': f'File headers must start with {titles_in_order}'}), 400

  # Read the first 2 columns (without headers) from the file
  records = df.iloc[:, :2].values.tolist()
  # Isolate the patent_ids to a separate array
  patent_ids = [record[0] for record in records if len(record) >= 1]
  update_user_fetching_patents(user_id, patent_ids, [], replace=True)
  thread = threading.Thread(
    target=bulk_fetch_by_ids,
    args=(app, patent_ids, records, user_id),
    daemon=True,
  )
  thread.start()
  return jsonify({
    'success': True, 
    'message': 'Batch processing started successfully'}
    ), 202

@app.route('/api/get-claims/<case_id>', methods=['GET'])
def get_claims_for_patent(case_id):
  user_id = get_user_id()
  if not user_id:
    print('\nUser ID is not in session')
    return jsonify({'success': False, 'message': 'User ID is not in session'}), 400
  print(f'LOG: {user_id} Getting Claims for Case: {case_id}')

  try:
    statusCode = 200
    resultBody = isolate_claims(case_id)
    if not resultBody['success']:
      if resultBody['message'] == 'Case not found':
        statusCode = 401
      elif resultBody['message'] == 'No viable document contents provided':
        statusCode = 402
      elif resultBody['message'] == 'No claims found':
        statusCode = 403
      elif resultBody['message'] == 'Rate Exceeded Error':
        statusCode = 429
      elif resultBody['message'] == 'Access Forbidden Error':
        statusCode = 405
      else:
        statusCode = 400
    return jsonify(resultBody), statusCode

  except Exception as e:
    print(f'\nERROR:Error getting claims data: {str(e)}')
    return jsonify({
      'success': False, 
      'message': f'Error getting claims for patent: {str(e)}'
      }), 500

def start_live_similarity_analysis_for_case(case_id, user_id=None, request_data=None):
  """
  Shared starter for single-case and portfolio analysis.

  Returns ``(result_dict, http_status)``. Spawns the same patent/product
  background threads as ``POST /api/similarity-analysis-live/<case_id>``.
  """
  if not case_id:
    return {'success': False, 'message': 'Case ID is required'}, 400

  case_data = get_case_by_id(case_id)
  if case_data is None:
    print(f'\nERROR: LiveSearch: Case not found for user: {user_id}')
    return {'success': False, 'message': 'Case not found'}, 404

  # Optional body overrides (same fields the UI may send); fall back to case.
  data = request_data if isinstance(request_data, dict) else {}
  ref_claims = data.get('claims') if data.get('claims') not in (None, [], {}) else case_data.get('claims')
  if ref_claims is None:
    ref_claims = case_data.get('claims')
  owners = data.get('owners') if data.get('owners') else case_data.get('owners', [])
  country = data.get('country') if data.get('country') not in (None, '') else case_data.get('country', '')
  keywords = data.get('keywords') if data.get('keywords') else case_data.get('keywords', [])
  ref_case_title = case_data.get('title', '')
  ids_to_avoid = case_data.get('excluded_case_ids', [])
  ref_case_id = str(case_data.get('_id', '')).split('_')[-1]
  titles_to_avoid = case_data.get('excluded_case_titles', [])
  search_limitations = case_data.get('search_limitations', {})
  if data.get('context') not in (None, ''):
    # context is consumed by product search via case updates elsewhere; keep on case path
    pass

  if (keywords is None) or (len(keywords) == 0):
    print(f'\nERROR: LiveSearch: Keywords are required for user: {user_id}')
    return {'success': False, 'message': 'Keywords are required', 'case_id': case_id}, 400
  if (ref_claims is None) or (ref_claims == []) or (ref_claims == {}):
    print(f'\nERROR: LiveSearch: Claims are required for user: {user_id}')
    return {'success': False, 'message': 'Claims are required', 'case_id': case_id}, 400

  if isinstance(ref_claims, list):
    if (len(ref_claims) == 0) or (ref_claims is None):
      return {'success': False, 'message': 'Claims are required', 'case_id': case_id}, 400
  else:
    if isinstance(ref_claims, dict) and len(ref_claims.keys()) == 0:
      return {'success': False, 'message': 'Claims are required', 'case_id': case_id}, 400

  if (len(owners) == 0) or (owners is None):
    owners = list(case_data.get('current_assignee') or [])
    if case_data.get('applicant'):
      owners.append(case_data['applicant'])
    owners.extend(case_data.get('inventors') or [])
    owners = [o.strip() for o in owners if isinstance(o, str) and o.strip()]
  if (len(owners) == 0) or (owners is None):
    print(f'\nERROR: LiveSearch: Owners are required for user: {user_id}')
    return {'success': False, 'message': 'Owners are required', 'case_id': case_id}, 400

  original_lang_asserted_claims = []
  original_lang_independent_claims = []
  original_lang_core_claims = []
  original_lang_pivotal_claims = []
  market_lang_asserted_claims = []
  market_lang_independent_claims = []
  market_lang_core_claims = []
  market_lang_pivotal_claims = []

  search_type = 'bucketed'
  if isinstance(ref_claims, list):
    search_type = 'generic'
    for i, claim in enumerate(ref_claims):
      if isinstance(claim, str) and claim.strip():
        original_lang_asserted_claims.append({
          'ref_claim_index': i,
          'text': claim.strip(),
        })
  if isinstance(ref_claims, dict):
    for key, claimData in ref_claims.items():
      if not isinstance(claimData, dict):
        continue
      try:
        claim_index = int(key)
      except (TypeError, ValueError):
        claim_index = key
      documented = (claimData.get('documented_claim', '') or '').strip()
      market = (claimData.get('market_language_claim', '') or '').strip()
      if claimData.get('claim_type') == 'asserted_claim':
        if documented:
          original_lang_asserted_claims.append({'ref_claim_index': claim_index, 'text': documented})
        if market:
          market_lang_asserted_claims.append({'ref_claim_index': claim_index, 'text': market})
      elif claimData.get('claim_type') == 'independent_claim':
        if documented:
          original_lang_independent_claims.append({'ref_claim_index': claim_index, 'text': documented})
        if market:
          market_lang_independent_claims.append({'ref_claim_index': claim_index, 'text': market})
      elif claimData.get('claim_type') == 'core_claim':
        if documented:
          original_lang_core_claims.append({'ref_claim_index': claim_index, 'text': documented})
        if market:
          market_lang_core_claims.append({'ref_claim_index': claim_index, 'text': market})
      elif claimData.get('claim_type') == 'pivotal_claim':
        if documented:
          original_lang_pivotal_claims.append({'ref_claim_index': claim_index, 'text': documented})
        if market:
          market_lang_pivotal_claims.append({'ref_claim_index': claim_index, 'text': market})

  update_case(case_id, {
    'product_analysis_time_taken': '',
    'patent_analysis_time_taken': '',
  })
  patent_thread = threading.Thread(
    target=start_patent_analysis,
    name=f'patent_analysis_{case_id}',
    args=(
      app,
      case_id,
      keywords,
      country,
      ref_case_title,
      ref_case_id,
      titles_to_avoid,
      ids_to_avoid,
      search_type,
      original_lang_asserted_claims,
      original_lang_independent_claims,
      original_lang_core_claims,
      original_lang_pivotal_claims),
    daemon=False,
  )
  patent_thread.start()

  product_thread = threading.Thread(
    target=start_product_analysis,
    name=f'product_analysis_{case_id}',
    args=(
      app,
      case_id,
      ref_case_title,
      keywords,
      owners,
      search_limitations,
      original_lang_asserted_claims,
      original_lang_independent_claims,
      original_lang_core_claims,
      original_lang_pivotal_claims,
      market_lang_asserted_claims,
      market_lang_independent_claims,
      market_lang_core_claims,
      market_lang_pivotal_claims,
      search_type),
    daemon=False,
  )
  product_thread.start()

  return {
    'success': True,
    'message': 'Product analysis started successfully',
    'case_id': case_id,
    'patent_thread_id': patent_thread.ident,
    'product_thread_id': product_thread.ident,
  }, 200


# NOTE: Current implementation. Need to be updated with new one later after testing.
@app.route('/api/similarity-analysis-live/<case_id>', methods=['POST'])
def live_similarity_analysis(case_id):
  data = request.get_json(silent=True)
  if data is None:
    # Allow empty body; case fields are used as defaults.
    data = {}
  user_id = get_user_id()
  if not user_id:
    print('\nERROR: LiveSearch: User ID is not in session')
    return jsonify({
      'success': False,
      'message': 'User ID is not in session'
      }), 400

  result, status = start_live_similarity_analysis_for_case(case_id, user_id=user_id, request_data=data)
  return jsonify(result), status


@app.route('/api/portfolio-analysis/<folder_id>', methods=['POST'])
def api_portfolio_analysis(folder_id):
  """
  Start live similarity analysis for every case in a folder portfolio.

  Use ``folder_id=unsorted`` for cases with no folder membership.
  Reuses ``start_live_similarity_analysis_for_case`` (same as single-case).
  """
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  request_data = request.get_json(silent=True) or {}
  folder_key = (folder_id or '').strip()
  if not folder_key:
    return jsonify({'success': False, 'message': 'folder_id is required'}), 400

  case_ids = []
  portfolio_label = folder_key

  if folder_key.lower() == 'unsorted':
    portfolio_label = 'unsorted'
    unsorted = get_unsorted_cases_for_user(user_id, include_fields=['_id'])
    case_ids = [str(c.get('_id')) for c in unsorted if c.get('_id')]
  else:
    folder = model_get_folder(folder_key)
    if not folder:
      return jsonify({'success': False, 'message': 'Folder not found'}), 404
    # Allow creator / owner / editors / viewers
    allowed = {
      folder.get('created_by'),
      folder.get('owner'),
      *(folder.get('editors') or []),
      *(folder.get('viewers') or []),
    }
    if user_id not in allowed:
      return jsonify({'success': False, 'message': 'Permission denied'}), 403
    portfolio_label = folder.get('name') or folder_key
    case_ids = [str(cid) for cid in (folder.get('cases') or []) if cid]

  # De-dupe while preserving order
  seen = set()
  ordered_ids = []
  for cid in case_ids:
    if cid not in seen:
      seen.add(cid)
      ordered_ids.append(cid)

  started = []
  skipped = []
  errors = []

  for cid in ordered_ids:
    try:
      result, status = start_live_similarity_analysis_for_case(
        cid,
        user_id=user_id,
        request_data=request_data,
      )
      if result.get('success'):
        started.append({
          'case_id': cid,
          'patent_thread_id': result.get('patent_thread_id'),
          'product_thread_id': result.get('product_thread_id'),
        })
      else:
        skipped.append({
          'case_id': cid,
          'message': result.get('message'),
          'status': status,
        })
    except Exception as e:
      print(f'ERROR: portfolio analysis failed for {cid}: {e}')
      errors.append({'case_id': cid, 'message': str(e)})

  return jsonify({
    'success': True,
    'message': f'Portfolio analysis kickoff complete for {portfolio_label}',
    'folder_id': folder_key,
    'portfolio': portfolio_label,
    'total': len(ordered_ids),
    'started_count': len(started),
    'skipped_count': len(skipped),
    'error_count': len(errors),
    'started': started,
    'skipped': skipped,
    'errors': errors,
  }), 200

@app.route('/api/document/<document_id>', methods=['GET'])
def get_document(document_id):
  user_id = get_user_id()
  if not user_id:
    print('\nUser ID is not in session')
    return jsonify({'success': False, 'message': 'User ID is not in session'}), 400

  print(f'LOG: {user_id} Getting Document: {document_id}')
  document = getDocumentById(document_id)

  if document['success']:
    doc = document['document']
    raw = doc.get('file_content', None)
    if raw is None:
      return jsonify({'success': False, 'message': 'No raw data found'}), 400
    file_bytes = bytes(raw)

    file_type = doc.get('file_type', 'application/octet-stream')
    if not doc.get('file_name'):
      if file_type == 'application/pdf':
        file_name = 'local_document.pdf'
      elif file_type in ('application/xml', 'text/xml'):
        file_name = 'local_document.xml'
      else:
        file_name = 'document.bin'
    else:
      file_name = doc.get('file_name')

    if file_type == 'application/pdf':
      return Response(
        stream_with_context(chunk_generator(file_bytes)),
        mimetype='application/pdf',
        headers={'Content-Disposition': f'inline; filename="{file_name}"'}
      ), 200
    if file_type in ('application/xml', 'text/xml'):
      return Response(
        stream_with_context(chunk_generator(file_bytes)),
        mimetype=file_type,
        headers={'Content-Disposition': f'inline; filename="{file_name}"'}
      ), 200
    return Response(
      stream_with_context(chunk_generator(file_bytes)),
      mimetype=file_type,
      headers={'Content-Disposition': f'attachment; filename="{file_name}"'}
    ), 200
  else:
    print(f"\nERROR: Error getting document: {document['message']}")
    return jsonify({'success': False, 'message': document['message']}), 400

@app.route('/api/proxy-document', methods=['POST'])
def get_document_content():
  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'document_url' not in data:
    return jsonify({'success': False, 'message': 'Document URL is required'}), 400
  
  document_url = data.get('document_url', None)
  headers = {}

  if 'uspto' in document_url.lower():
    headers = {"X-API-KEY": getEnvKey('uspto')}
  try:  
    response = requests.get(document_url, headers=headers, stream=True)
    print(f'\nLOG: Streaming Document Content from USPTO : {response}')
    return Response(
      response.iter_content(chunk_size=8192), 
      content_type=response.headers.get('Content-Type', 'application/octet-stream')
      )
  except Exception as e:
    print(f'\nERROR: Error fetching document content: {str(e)}')
    return jsonify({'success': False, 'message': f'Error fetching document content: {str(e)}'}), 500

@app.route('/api/check-same-patent', methods=['POST'])
def check_same_patent():
  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'case_title' not in data:
    return jsonify({'success': False, 'message': 'Case title is required'}), 400
  if 'infringement_title' not in data:
    return jsonify({'success': False, 'message': 'Infringement title is required'}), 400
  
  case_title = data.get('case_title', '').strip().lower()
  infringement_title = data.get('infringement_title', '').strip().lower()
  return jsonify({'success': True, 'message': 'Same patent check completed', 'same_as_patent': areSimilarStrings(case_title, infringement_title)}), 200

@app.route('/api/infringement-details/<case_id>', methods=['GET'])
def get_infringement_details(case_id):
  #TODO: Add function information to swagger
  user_id = get_user_id()
  if not user_id:
    print('\nUser ID is not in session')
    return jsonify({'success': False, 'message': 'User ID is not in session'}), 400
  print(f'LOG: {user_id} Getting Infringement Details for Case: {case_id}')
  try:
    case_data = get_case_by_id(case_id)
    if case_data is None:
      print(f'\nERROR: Error getting infringement details: Case not found')
      return jsonify({'success': False, 'message': 'Case not found'}), 404
    infringement_details = case_data.get('infringement_details', [])
    if (len(infringement_details) == 0) or (infringement_details is None):
      print(f'\nERROR: Error getting infringement details: No infringement details found')
      return jsonify({'success': False, 'message': 'No infringement details found'}), 400
    # Calculate Chart Data
    chart_data = []
    claims = case_data.get('claims', [])
    for claim in claims:
      infringement_count = 0
      infringing_ids = []
      for infringement in infringement_details:
        similar_claims = infringement.get('similar_claims', [])
        for similar_claim in similar_claims:
          current_claim = similar_claim.get('claim', '')

    return jsonify({
      'success': True, 
      'message': 'Infringement details retrieved successfully', 
      'infringement_details': {
        'title': case_data.get('title', ''),
        'claims': claims,
        'infringements': infringement_details
      }
      }), 200
  except Exception as e:
    print(f'\nERROR:Error getting infringement details data: {str(e)}')
    return jsonify({'success': False, 'message': f'Error getting infringement details for patent: {str(e)}'}), 500

@app.route('/api/generate-patent-summary/<case_id>', methods=['POST'])
def generate_patent_summary(case_id):
  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  
  case_data = get_case_by_id(case_id)
  if case_data is None:
    return jsonify({'success': False, 'message': 'Case not found'}), 404
  
  document_urls = case_data.get('document_urls', [])
  document_contents = []
  for document in document_urls:
    content  = readDocumentFromUrl(document, headers={"X-API-KEY": getEnvKey('uspto')})
    document_contents.append(content)

  if (len(document_contents) == 0) or (document_contents is None):
    return jsonify({'success': False, 'message': 'No viable document contents provided'}), 400

  complete_document_contents = ""
  for content in document_contents:
    if content.strip() != "":
      complete_document_contents = f"{complete_document_contents}\n\n{content}"
  
  if complete_document_contents.strip() == "":
    return jsonify({'success': False, 'message': 'No viable document contents provided'}), 400

  summary = get_patent_summary(complete_document_contents)
  return jsonify({
    'success': True, 
    'message': 'Patent summary generated successfully', 
    'summary': summary}), 200

@app.route('/api/generate-patent-description/<case_id>', methods=['POST'])
def generate_patent_description(case_id):
  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  
  resultBody = generate_patent_description(case_id)
  statusCode = 200
  if not resultBody['success']:
    if resultBody['message'] == 'Case not found':
      statusCode = 401
    elif resultBody['message'] == 'No viable document contents provided':
      statusCode = 402
    else:
      statusCode = 400
  return jsonify(resultBody), statusCode
  
INFRINGEMENT_CHART_ERROR_RESPONSES = {
  'CASE_NOT_FOUND': (404, 'Case not found.'),
  'NO_PARENT_CLAIMS': (422, 'This case has no claims. Add claims before generating an infringement chart.'),
  'NO_INFRINGEMENTS': (422, 'No infringements have been added for this case yet.'),
  'INFRINGEMENT_CLAIMS_MISSING': (422, 'Infringements exist but contain no claims to compare.'),
}

@app.route('/api/infringement-chart/<case_id>', methods=['GET'])
def getInfringementChart(case_id):
  """
  Get infringement chart rows for a case.
  ---
  tags:
    - Infringements
  summary: Build chart data for parent-vs-infringing claims
  description: |
    Returns chart rows computed from case claims and stored infringing claims.
    Requires an authenticated session (user_id in session or X-User-ID header)
    and a case_id path parameter.

    The endpoint computes embedding cosine scores for every (parent claim ×
    infringing patent claim) pair, keeps pairs with score above the threshold,
    and stores them in `infringements[i].infringements` as an array of objects.
    A prior Gemini single-object analysis is copied to `gemini_infringement`
    when present. The response flattens all pairs into `chart_data`.

    On non-success, the response includes a machine-readable `error_code`:

      - `NO_SESSION` (401) — no user_id in session/header.
      - `CASE_NOT_FOUND` (404) — no case for the given case_id.
      - `NO_PARENT_CLAIMS` (422) — the case has no usable claims.
      - `NO_INFRINGEMENTS` (422) — the case has no infringements saved.
      - `INFRINGEMENT_CLAIMS_MISSING` (422) — infringements exist but none has
        claims populated.
      - `NO_MATCHES_ABOVE_THRESHOLD` (200) — pipeline ran but no pair met the
        similarity threshold; `chart_data` is `[]`.
      - `INTERNAL_ERROR` (500) — unhandled server error.
  security:
    - session: []
  parameters:
    - name: case_id
      in: path
      required: true
      type: string
      description: Unique case identifier.
  responses:
    200:
      description: |
        Pipeline ran successfully. `chart_data` contains the rows. When
        `error_code` is `NO_MATCHES_ABOVE_THRESHOLD`, the array is empty.
      schema:
        type: object
        properties:
          success:
            type: boolean
            example: true
          error_code:
            type: string
            example: NO_MATCHES_ABOVE_THRESHOLD
          chart_data:
            type: array
            items:
              type: object
              properties:
                ref_claim:
                  type: string
                  example: "1. A device comprising..."
                infringing_claim:
                  type: string
                  example: "A semiconductor device including..."
                similarity_score:
                  type: number
                  format: float
                  example: 0.81
                evaluation_method:
                  type: string
                  example: embedding_cosine
                last_evaluated:
                  type: string
                  example: "2026-05-01T15:30:00Z"
    401:
      description: Missing user session (`error_code: NO_SESSION`).
    404:
      description: Case not found (`error_code: CASE_NOT_FOUND`).
    422:
      description: |
        Case is missing data needed to build a chart. `error_code` is one of
        `NO_PARENT_CLAIMS`, `NO_INFRINGEMENTS`, or `INFRINGEMENT_CLAIMS_MISSING`.
    500:
      description: Internal server error (`error_code: INTERNAL_ERROR`).
  """
  user_id = get_user_id()
  if not user_id:
    print('\nERROR:User ID is not in session')
    return jsonify({
      'success': False,
      'error_code': 'NO_SESSION',
      'message': 'User ID is not in session',
    }), 401
  print(f'LOG: {user_id} Getting Infringement Chart for Case: {case_id}')
  try:
    result = get_case_infringement_chart(case_id)
    if not result['success']:
      if result['error_code'] == 'NO_MATCHES_ABOVE_THRESHOLD':
        return jsonify(result), 200
      return jsonify(result), result['status_code']

    infringement_chart = result['chart_data']
    patent_chart_data = result['patent_chart_data']
    product_chart_data = result['product_chart_data']
    rows_count = len(infringement_chart) if infringement_chart is not None else 0
    print(f'LOG: Infringement Chart rows: {rows_count}')

    return jsonify({
      'success': True,
      'chart_data': infringement_chart,
      'patent_chart_data': patent_chart_data,
      'product_chart_data': product_chart_data
    }), 200
  except Exception as e:
    print(f'\nERROR:Error getting infringement chart data: {str(e)}')
    return jsonify({
      'success': False,
      'error_code': 'INTERNAL_ERROR',
      'message': f'Error getting infringement chart for patent: {str(e)}',
    }), 500

@app.route('/api/test-new-infringement-analysis', methods=['POST'])
def test_new_infringement_analysis():
  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'keywords' not in data:
    return jsonify({'success': False, 'message': 'Keywords are required'}), 400
  if 'country' not in data:
    return jsonify({'success': False, 'message': 'Country is required'}), 400
  
  search_results = searchPatentSourcesNew(data['keywords'], data['country'], data['claims'], data['context'])
  return jsonify({'success': True, 'message': 'New infringement analysis completed', 'search_results': search_results}), 200

@app.route('/api/search-history', methods=['GET'])
def get_search_history_route():
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401
  page = request.args.get('page', 1, type=int)
  search_history = get_search_history(user_id, page=page)
  return jsonify({
      'success': True,
      'message': 'Search history retrieved successfully',
      'items': search_history.get('items', []),
      'pagination': search_history.get('pagination', {})
  }), 200

@app.route('/api/search', methods=['POST'])
def search():
  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'search_query' not in data:
    return jsonify({'success': False, 'message': 'Search query is required'}), 400
  
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  search_query = data.get('search_query', '')
  page = request.args.get('page', 1, type=int)
  search_results = search_cases(search_query, user_id, page=page)
  return jsonify({
    'success': True, 
    'message': 'Search completed successfully', 
    'items': search_results.get('items', []),
    'pagination': search_results.get('pagination', {})
    }), 200

@app.route('/api/add-search-history', methods=['POST'])
def add_search_history():
  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'search_query' not in data:
    return jsonify({'success': False, 'message': 'Search query is required'}), 400
  if 'search_results' not in data:
    return jsonify({'success': False, 'message': 'Search results are required'}), 400
  
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  search_query = data.get('search_query', '')
  search_results = data.get('search_results', [])
  if (len(search_results) == 0) or (search_results is None):
    return jsonify({'success': False, 'message': 'No search results provided'}), 400
    
  added = add_search_history(user_id, search_query, search_results)
  if not added:
    return jsonify({'success': False, 'message': 'Failed to add search history'}), 400
  return jsonify({'success': True, 'message': 'Search history added successfully', 'search_results': search_results}), 200

# ─────────────────────────────────────────────────────────────────────────────
# Endpoints for Folders CRUD Operations
# ─────────────────────────────────────────────────────────────────────────────

@app.route('/api/folders/list', methods=['GET'])
def get_folders():
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False, 
      'message': 'Not authenticated'
      }), 401
  folders = model_list_folders(user_id)
  return jsonify({
    'success': True, 
    'message': 'Folders retrieved successfully', 
    'folders': folders
    }), 200
  
@app.route('/api/folders/get/<folder_id>', methods=['GET'])
def api_get_folder(folder_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False,
      'message': 'Not authenticated'
      }), 401
  folder = model_get_folder(folder_id)
  if folder is None:
    return jsonify({
      'success': False,
      'message': 'Folder not found'
      }), 404

  creator_id = folder.get('created_by')
  editors = folder.get('editors') or []
  viewers = folder.get('viewers') or []
  if (user_id not in editors) and (user_id not in viewers) and (user_id != creator_id):
    return jsonify({
      'success': False,
      'message': 'Access Permission denied to folder'
      }), 403

  return jsonify({
    'success': True,
    'message': 'Folder retrieved successfully',
    'folder': folder
  }), 200

@app.route('/api/folders/delete/<folder_id>', methods=['POST'])
def api_delete_folder(folder_id):
  """
  Delete a folder.
  Caller must be the folder creator or owner.
  If delete_all_cases is true, every case in the folder is deleted (delete_case_ids is ignored).
  If delete_all_cases is false, delete_case_ids is required (may be empty). Listed cases
  are deleted; remaining cases are unlinked from the folder, not deleted.
  The folder is removed first. Case delete/unlink problems are returned as 200 with errors.
  ---
  tags:
    - Folders
  summary: Delete a folder
  description: |
    Deletes a folder. Only the folder creator or owner may call this.
    Requires an authenticated session (user_id in session or X-User-ID header)
    and a folder_id path parameter.
    JSON body:
    - delete_all_cases (boolean, required): if true, try to delete every case in the folder.
      delete_case_ids is ignored.
    - delete_case_ids (array of strings, required when delete_all_cases is false): case ids
      to delete. Empty list means delete the folder only and unlink all remaining cases.
    Surviving cases (not deleted, or delete failed) have this folder id removed from
    their folders list. User-profile folder links are not updated yet.
    A case deleted here is removed globally, including from other folders.
  security:
    - session: []
  parameters:
    - in: path
      name: folder_id
      required: true
      type: string
      description: Folder id to delete
    - in: body
      name: body
      required: true
      schema:
        type: object
        required:
          - delete_all_cases
        properties:
          delete_all_cases:
            type: boolean
            description: If true, delete all cases in the folder. If false, use delete_case_ids.
          delete_case_ids:
            type: array
            items:
              type: string
            description: Case ids to delete when delete_all_cases is false. Required key in that case; may be empty.
  responses:
    200:
      description: |
        Folder deleted. success true if every requested case delete/unlink succeeded.
        success false if the folder was deleted but some cases could not be deleted or unlinked.
        Body includes deleted_case_ids and, on partial failure, errors.
    400:
      description: Missing/invalid JSON body, missing delete_all_cases, missing delete_case_ids when required, permission denied, folder not found, or other ValueError from delete_folder
    401:
      description: Not authenticated
  """
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False,
      'message': 'Not authenticated'
      }), 401
  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'delete_all_cases' not in data:
    return jsonify({'success': False, 'message': 'Delete all cases is required'}), 400
  delete_all_cases = data.get('delete_all_cases', False)
  delete_case_ids = []
  if not delete_all_cases:
    if 'delete_case_ids' not in data:
      return jsonify({'success': False, 'message': 'Delete case IDs are required'}), 400
    delete_case_ids = data.get('delete_case_ids', [])
  try:
    case_remove_errors, deleted_case_ids = model_delete_folder(user_id, folder_id, delete_all_cases, delete_case_ids)
    if len(case_remove_errors) > 0:
      # Returns list of errors faced and list of cases that were deleted
      return jsonify({
        'success': False, 
        'message': f'Folder deleted, but {len(case_remove_errors)} errors were faced when deleting/unlinking cases', 
        'errors': case_remove_errors,
        'deleted_case_ids': deleted_case_ids
        }), 200
    return jsonify({
      'success': True, 
      'message': 'Folder deleted successfully', 
      'deleted_case_ids': deleted_case_ids
      }), 200
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400

@app.route('/api/folders/create', methods=['POST'])
def api_create_folder():
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False, 
      'message': 'Not authenticated'
      }), 401

  creator_profile = get_user_profile(user_id)
  if creator_profile is None:
    return jsonify({
      'success': False,
      'message': 'Permission denied'
      }), 403
  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'folder_name' not in data:
    return jsonify({'success': False, 'message': 'Folder name is required'}), 400
  
  folder_name = data.get('folder_name', '')
  viewers = data.get('viewers', [])
  editors = data.get('editors', [])
  cases = data.get('cases', [])

  profile_update_errors = []

  if len(folder_name.strip()) == 0:
    return jsonify({'success': False, 'message': 'Folder name cannot be empty'}), 400  

  try:
    folder_id = model_create_folder(user_id, folder_name, viewers, editors, cases)
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400

  creator_folders = list(creator_profile.get('folders') or [])
  if folder_id not in creator_folders:
    creator_folders.append(folder_id)
  creator_update_result = update_user({'folders': creator_folders}, user_id)
  if not creator_update_result.get('success'):
    profile_update_errors.append(f'Failed to update creator profile: {user_id}')

  for viewer_id in viewers:
    viewer_profile = get_user_profile(viewer_id)
    if viewer_profile is None:
      profile_update_errors.append(f'Invalid viewer: {viewer_id}')
    else:
      viewer_folders = list(viewer_profile.get('folders') or [])
      if folder_id not in viewer_folders:
        viewer_folders.append(folder_id)
      viewer_update_result = update_user({'folders': viewer_folders}, viewer_id)
      if not viewer_update_result.get('success'):
        profile_update_errors.append(f'Failed to update viewer profile: {viewer_id}')
    
  for editor_id in editors:
    editor_profile = get_user_profile(editor_id)
    if editor_profile is None:
      profile_update_errors.append(f'Invalid editor: {editor_id}')
    else:
      editor_folders = list(editor_profile.get('folders') or [])
      if folder_id not in editor_folders:
        editor_folders.append(folder_id)
      editor_update_result = update_user({'folders': editor_folders}, editor_id)
      if not editor_update_result.get('success'):
        profile_update_errors.append(f'Failed to update editor profile: {editor_id}')

  folder = model_get_folder(folder_id)
  return jsonify({
    'success': True, 
    'message': 'Folder created successfully', 
    'profile_update_errors': profile_update_errors,
    'folder': folder
    }), 200

@app.route('/api/folders/rename/<folder_id>', methods=['POST'])
def api_rename_folder(folder_id):
  """
  Rename a folder.
  Caller must be the folder creator, owner, or an editor.
  Empty or whitespace-only names are rejected. Same name as current is success with no write.
  ---
  tags:
    - Folders
  summary: Rename a folder
  description: |
    Updates a folder's name. Creator, owner, or editor may call this.
    Requires an authenticated session (user_id in session or X-User-ID header)
    and a folder_id path parameter.
    JSON body:
    - new_name (string, required): non-empty after trim.
    Returns the updated folder. If new_name matches the current name, returns 200
    without changing the document.
  security:
    - session: []
  parameters:
    - in: path
      name: folder_id
      required: true
      type: string
      description: Folder id to rename
    - in: body
      name: body
      required: true
      schema:
        type: object
        required:
          - new_name
        properties:
          new_name:
            type: string
            description: New folder name (trimmed; must not be empty)
  responses:
    200:
      description: Folder renamed (or already had this name). Body includes folder.
    400:
      description: Missing/invalid JSON body, missing or empty new_name, or rename failed
    401:
      description: Not authenticated
    403:
      description: Caller profile missing, or caller is not creator/owner/editor
    404:
      description: Folder not found
  """
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False,
      'message': 'Not authenticated'
      }), 401
  
  if get_user_profile(user_id) is None:
    return jsonify({
      'success': False,
      'message': 'Permission denied'
      }), 403

  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'new_name' not in data:
    return jsonify({'success': False, 'message': 'New name is required'}), 400

  new_name = str(data.get('new_name', '')).strip()
  if not new_name:
    return jsonify({'success': False, 'message': 'New name cannot be empty'}), 400
  try:
    model_rename_folder(folder_id, new_name, user_id)
    return jsonify({
      'success': True,
      'message': 'Folder renamed successfully',
      'folder': model_get_folder(folder_id)
      }), 200
  except ValueError as e:
    if 'permission denied' in str(e).lower():
      return jsonify({
        'success': False,
        'message': 'Edit Permission denied to folder'
        }), 403
    if 'folder not found' in str(e).lower():
      return jsonify({
        'success': False,
        'message': 'Invalid folder id'
        }), 404
    return jsonify({'success': False, 'message': str(e)}), 400
  
@app.route('/api/folders/add-viewer/<folder_id>', methods=['POST'])
def api_add_viewer_to_folder(folder_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False,
      'message': 'Not authenticated'
      }), 401

  if get_user_profile(user_id) is None:
    return jsonify({
      'success': False,
      'message': 'Permission denied'
      }), 403

  folder = model_get_folder(folder_id)
  if folder is None:
    return jsonify({
      'success': False,
      'message': 'Invalid folder id'
      }), 404

  creator_id = folder.get('created_by')
  editors = folder.get('editors') or []
  if (user_id not in editors) and (user_id != creator_id):
    return jsonify({
      'success': False,
      'message': 'Edit Permission denied to folder'
      }), 403

  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'viewer_id' not in data:
    return jsonify({'success': False, 'message': 'Viewer ID is required'}), 400

  viewer_id = str(data.get('viewer_id', '')).strip()
  if not viewer_id:
    return jsonify({'success': False, 'message': 'Viewer ID cannot be empty'}), 400

  viewer_profile = get_user_profile(viewer_id)
  if viewer_profile is None:
    return jsonify({
      'success': False,
      'message': 'Invalid viewer'
      }), 400

  try:
    add_viewer_flag = model_add_viewer_to_folder(folder_id, viewer_id)
    if not add_viewer_flag:
      return jsonify({
        'success': False,
        'message': 'Failed to add viewer to folder'
        }), 400
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400

  viewer_folders = list(viewer_profile.get('folders') or [])
  if folder_id not in viewer_folders:
    viewer_folders.append(folder_id)
  update_result = update_user({'folders': viewer_folders}, viewer_id)
  if not update_result.get('success'):
    return jsonify({
      'success': False,
      'message': update_result.get('message', 'Failed to update viewer profile')
      }), 500

  return jsonify({
    'success': True,
    'message': 'Viewer added to folder successfully',
    'folder': model_get_folder(folder_id),
  }), 200

@app.route('/api/folders/remove-viewer/<folder_id>', methods=['POST'])
def api_remove_viewer_from_folder(folder_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False,
      'message': 'Not authenticated'
      }), 401

  if get_user_profile(user_id) is None:
    return jsonify({
      'success': False,
      'message': 'Permission denied'
      }), 403

  folder = model_get_folder(folder_id)
  if folder is None:
    return jsonify({
      'success': False,
      'message': 'Invalid folder id'
      }), 404

  creator_id = folder.get('created_by')
  editors = folder.get('editors') or []
  if (user_id not in editors) and (user_id != creator_id):
    return jsonify({
      'success': False,
      'message': 'Edit Permission denied to folder'
      }), 403

  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'viewer_id' not in data:
    return jsonify({'success': False, 'message': 'Viewer ID is required'}), 400

  viewer_id = str(data.get('viewer_id', '')).strip()
  if not viewer_id:
    return jsonify({'success': False, 'message': 'Viewer ID cannot be empty'}), 400

  viewer_profile = get_user_profile(viewer_id)
  if viewer_profile is None:
    return jsonify({
      'success': False,
      'message': 'Invalid viewer'
      }), 400

  try:
    add_viewer_flag = model_remove_viewer_from_folder(folder_id, viewer_id)
    if not add_viewer_flag:
      return jsonify({
        'success': False,
        'message': 'Failed to remove viewer from folder'
        }), 400
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400

  viewer_folders = list(viewer_profile.get('folders') or [])
  if folder_id in viewer_folders:
    viewer_folders.remove(folder_id)
  update_result = update_user({'folders': viewer_folders}, viewer_id)
  if not update_result.get('success'):
    return jsonify({
      'success': False,
      'message': update_result.get('message', 'Failed to update viewer profile')
      }), 500

  return jsonify({
    'success': True,
    'message': 'Viewer removed from folder successfully',
    'folder': model_get_folder(folder_id),
  }), 200

@app.route('/api/folders/add-editor/<folder_id>', methods=['POST'])
def api_add_editor_to_folder(folder_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False,
      'message': 'Not authenticated'
      }), 401

  if get_user_profile(user_id) is None:
    return jsonify({
      'success': False,
      'message': 'Permission denied'
      }), 403

  folder = model_get_folder(folder_id)
  if folder is None:
    return jsonify({
      'success': False,
      'message': 'Invalid folder id'
      }), 404

  creator_id = folder.get('created_by')
  editors = folder.get('editors') or []
  if (user_id not in editors) and (user_id != creator_id):
    return jsonify({
      'success': False,
      'message': 'Edit Permission denied to folder'
      }), 403

  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'editor_id' not in data:
    return jsonify({'success': False, 'message': 'Editor ID is required'}), 400

  editor_id = str(data.get('editor_id', '')).strip()
  if not editor_id:
    return jsonify({'success': False, 'message': 'Editor ID cannot be empty'}), 400

  editor_profile = get_user_profile(editor_id)
  if editor_profile is None:
    return jsonify({
      'success': False,
      'message': 'Invalid editor'
      }), 400

  try:
    add_editor_flag = model_add_editor_to_folder(folder_id, editor_id)
    if not add_editor_flag:
      return jsonify({
        'success': False,
        'message': 'Failed to add editor to folder'
        }), 400
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400

  editor_folders = list(editor_profile.get('folders') or [])
  if folder_id not in editor_folders:
    editor_folders.append(folder_id)
  update_result = update_user({'folders': editor_folders}, editor_id)
  if not update_result.get('success'):
    return jsonify({
      'success': False,
      'message': update_result.get('message', 'Failed to update editor profile')
      }), 500

  return jsonify({
    'success': True,
    'message': 'Editor added to folder successfully',
    'folder': model_get_folder(folder_id),
  }), 200

@app.route('/api/folders/remove-editor/<folder_id>', methods=['POST'])
def api_remove_editor_from_folder(folder_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False,
      'message': 'Not authenticated'
      }), 401

  if get_user_profile(user_id) is None:
    return jsonify({
      'success': False,
      'message': 'Permission denied'
      }), 403

  folder = model_get_folder(folder_id)
  if folder is None:
    return jsonify({
      'success': False,
      'message': 'Invalid folder id'
      }), 404

  creator_id = folder.get('created_by')
  editors = folder.get('editors') or []
  if (user_id not in editors) and (user_id != creator_id):
    return jsonify({
      'success': False,
      'message': 'Edit Permission denied to folder'
      }), 403

  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'editor_id' not in data:
    return jsonify({'success': False, 'message': 'Editor ID is required'}), 400

  editor_id = str(data.get('editor_id', '')).strip()
  if not editor_id:
    return jsonify({'success': False, 'message': 'Editor ID cannot be empty'}), 400

  editor_profile = get_user_profile(editor_id)
  if editor_profile is None:
    return jsonify({
      'success': False,
      'message': 'Invalid editor'
      }), 400

  try:
    add_editor_flag = model_remove_editor_from_folder(folder_id, editor_id)
    if not add_editor_flag:
      return jsonify({
        'success': False,
        'message': 'Failed to remove editor from folder'
        }), 400
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400

  editor_folders = list(editor_profile.get('folders') or [])
  if folder_id in editor_folders:
    editor_folders.remove(folder_id)
  update_result = update_user({'folders': editor_folders}, editor_id)
  if not update_result.get('success'):
    return jsonify({
      'success': False,
      'message': update_result.get('message', 'Failed to update editor profile')
      }), 500

  return jsonify({
    'success': True,
    'message': 'Editor removed from folder successfully',
    'folder': model_get_folder(folder_id),
  }), 200

@app.route('/api/folders/add-case/<folder_id>', methods=['POST'])
def api_add_case_to_folder(folder_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False,
      'message': 'Not authenticated'
      }), 401

  if get_user_profile(user_id) is None:
    return jsonify({
      'success': False,
      'message': 'Permission denied'
      }), 403

  folder = model_get_folder(folder_id)
  if folder is None:
    return jsonify({
      'success': False,
      'message': 'Invalid folder id'
      }), 404

  creator_id = folder.get('created_by')
  editors = folder.get('editors') or []
  if (user_id not in editors) and (user_id != creator_id):
    return jsonify({
      'success': False,
      'message': 'Edit Permission denied to folder'
      }), 403

  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'case_id' not in data:
    return jsonify({'success': False, 'message': 'Case ID is required'}), 400

  case_id = str(data.get('case_id', '')).strip()
  if not case_id:
    return jsonify({'success': False, 'message': 'Case ID cannot be empty'}), 400

  case_data = get_case_by_id(case_id)
  if case_data is None:
    return jsonify({'success': False, 'message': 'Case not found'}), 404

  try:
    add_case_flag = model_add_case_to_folder(folder_id, case_id, user_id)
    if not add_case_flag:
      return jsonify({
        'success': False,
        'message': 'Failed to add case to folder'
        }), 400
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400

  return jsonify({
    'success': True,
    'message': 'Case added to folder successfully',
    'folder': model_get_folder(folder_id),
  }), 200

@app.route('/api/folders/remove-case/<folder_id>', methods=['POST'])
def api_remove_case_from_folder(folder_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({
      'success': False,
      'message': 'Not authenticated'
      }), 401

  if get_user_profile(user_id) is None:
    return jsonify({
      'success': False,
      'message': 'Permission denied'
      }), 403

  folder = model_get_folder(folder_id)
  if folder is None:
    return jsonify({
      'success': False,
      'message': 'Invalid folder id'
      }), 404

  creator_id = folder.get('created_by')
  editors = folder.get('editors') or []
  if (user_id not in editors) and (user_id != creator_id):
    return jsonify({
      'success': False,
      'message': 'Edit Permission denied to folder'
      }), 403

  data = request.get_json()
  if data is None:
    return jsonify({'success': False, 'message': 'No data provided'}), 400
  if 'case_id' not in data:
    return jsonify({'success': False, 'message': 'Case ID is required'}), 400

  case_id = str(data.get('case_id', '')).strip()
  if not case_id:
    return jsonify({'success': False, 'message': 'Case ID cannot be empty'}), 400

  case_data = get_case_by_id(case_id)
  if case_data is None:
    return jsonify({'success': False, 'message': 'Case not found'}), 404

  try:
    remove_case_flag = model_remove_case_from_folder(folder_id, case_id, user_id)
    if not remove_case_flag:
      return jsonify({
        'success': False,
        'message': 'Failed to remove case from folder'
        }), 400
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400

  return jsonify({
    'success': True,
    'message': 'Case removed from folder successfully',
    'folder': model_get_folder(folder_id),
  }), 200

# ─────────────────────────────────────────────────────────────────────────────
# Infringement CRUD endpoints
#
# All operations are case-scoped: every endpoint requires a case_id in the
# path and a user_id that resolves to an existing user. Bodies carry user_id
# for POST/PUT/DELETE; GET falls back to the X-User-ID header / session via
# get_user_id() for parity with the rest of the API.
# ─────────────────────────────────────────────────────────────────────────────

def _resolve_infringement_request(case_id, body_data=None, require_body=False):
  """
  Shared validation for infringement routes.

  Returns ``(user_id, case, error_response)``. When ``error_response`` is not
  None, the route should return it directly.
  """
  if require_body and body_data is None:
    return None, None, (jsonify({'success': False, 'message': 'No data provided'}), 400)

  user_id = None
  if body_data is not None:
    user_id = body_data.get('user_id')
  if not user_id:
    user_id = get_user_id()
  if not user_id:
    return None, None, (jsonify({'success': False, 'message': 'user_id is required'}), 400)

  if get_user_profile(user_id) is None:
    return None, None, (jsonify({'success': False, 'message': 'User not found'}), 404)

  if not case_id:
    return None, None, (jsonify({'success': False, 'message': 'case_id is required'}), 400)

  case = get_case_by_id(case_id)
  if case is None:
    return None, None, (jsonify({'success': False, 'message': 'Case not found'}), 404)

  return user_id, case, None

@app.route('/api/cases/<case_id>/infringements', methods=['GET'])
def list_case_infringements(case_id):
  """
  List infringements for a case, optionally filtered by a created_at range.
  ---
  tags:
    - Infringements
  parameters:
    - name: case_id
      in: path
      required: true
      type: string
    - name: start_date
      in: query
      required: false
      type: string
      description: ISO-8601 timestamp; lower bound for created_at (inclusive).
    - name: end_date
      in: query
      required: false
      type: string
      description: ISO-8601 timestamp; upper bound for created_at (inclusive).
  responses:
    200:
      description: Infringements retrieved successfully.
    400:
      description: Missing user_id or case_id.
    404:
      description: User or case not found.
  """
  user_id, case, error = _resolve_infringement_request(case_id)
  if error is not None:
    return error
  print(f'LOG: {user_id} List Infringements for Case: {case_id}')

  start_date = request.args.get('start_date') or None
  end_date = request.args.get('end_date') or None

  if start_date or end_date:
    result = _model_get_infringements_by_created_date(case_id, start_date=start_date, end_date=end_date)
  else:
    result = _model_get_infringements_by_parent_case_id(case_id)

  status = 200 if result.get('success') else 500
  return jsonify(result), status

@app.route('/api/cases/<case_id>/infringements/<infringement_id>', methods=['GET'])
def get_case_infringement(case_id, infringement_id):
  """
  Fetch a single infringement scoped to the given case.
  ---
  tags:
    - Infringements
  parameters:
    - name: case_id
      in: path
      required: true
      type: string
    - name: infringement_id
      in: path
      required: true
      type: string
  responses:
    200:
      description: Infringement retrieved successfully.
    400:
      description: Missing user_id or case_id.
    404:
      description: User, case, or infringement not found.
  """
  user_id, case, error = _resolve_infringement_request(case_id)
  if error is not None:
    return error
  print(f'LOG: {user_id} Get Infringement {infringement_id} for Case: {case_id}')

  result = _model_get_infringement_by_id(infringement_id, parent_case_id=case_id)
  status = 200 if result.get('success') else 404
  return jsonify(result), status

@app.route('/api/cases/<case_id>/infringements/<infringement_id>', methods=['PUT'])
def update_case_infringement(case_id, infringement_id):
  """
  Update an existing infringement scoped to the given case.

  Body shape:
    { "user_id": str, "update_data": { ... } }
  ---
  tags:
    - Infringements
  parameters:
    - name: case_id
      in: path
      required: true
      type: string
    - name: infringement_id
      in: path
      required: true
      type: string
  responses:
    200:
      description: Infringement updated successfully.
    400:
      description: Missing user_id, case_id, or update_data.
    404:
      description: User, case, or infringement not found.
  """
  data = request.get_json(silent=True)
  user_id, case, error = _resolve_infringement_request(case_id, body_data=data, require_body=True)
  if error is not None:
    return error
  print(f'LOG: {user_id} Update Infringement {infringement_id} for Case: {case_id}')

  update_data = data.get('update_data')
  if not isinstance(update_data, dict) or len(update_data) == 0:
    return jsonify({'success': False, 'message': 'update_data must be a non-empty object'}), 400

  update_data.pop('_id', None)
  update_data.pop('parent_case_id', None)

  result = _model_update_infringement_by_id(infringement_id, update_data, parent_case_id=case_id)
  status = 200 if result.get('success') else 404
  return jsonify(result), status

@app.route('/api/cases/<case_id>/infringements/<infringement_id>', methods=['DELETE'])
def delete_case_infringement(case_id, infringement_id):
  """
  Delete a single infringement scoped to the given case.

  Body shape:
    { "user_id": str }
  ---
  tags:
    - Infringements
  parameters:
    - name: case_id
      in: path
      required: true
      type: string
    - name: infringement_id
      in: path
      required: true
      type: string
  responses:
    200:
      description: Infringement deleted successfully.
    400:
      description: Missing user_id or case_id.
    404:
      description: User, case, or infringement not found.
  """
  data = request.get_json(silent=True)
  user_id, case, error = _resolve_infringement_request(case_id, body_data=data)
  if error is not None:
    return error
  print(f'LOG: {user_id} Delete Infringement {infringement_id} for Case: {case_id}')

  result = _model_delete_infringement_by_id(infringement_id, parent_case_id=case_id)
  status = 200 if result.get('success') else 404
  return jsonify(result), status

# ── Notes ──────────────────────────────────────────────────────────────

@app.route('/api/add-note', methods=['POST'])
def api_add_note():
  """
  Create a note pinned to a case section.
  Body: case_id, section, note. user_id from auth header/session.
  """
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  data = request.get_json(silent=True) or {}
  case_id = data.get('case_id')
  section = data.get('section')
  note = data.get('note')

  if not case_id:
    return jsonify({'success': False, 'message': 'case_id is required'}), 400
  if section is None:
    return jsonify({'success': False, 'message': 'section is required'}), 400

  ok, note_or_err = model_validate_note_content(note)
  if not ok:
    return jsonify({'success': False, 'message': note_or_err}), 400

  case = get_case_by_id(case_id, apply_infringement_filters=False)
  if case is None:
    return jsonify({'success': False, 'message': 'Case not found'}), 404

  result = model_create_note(case_id, user_id, section, note_or_err)
  if not result.get('success'):
    status = 409 if 'already exists' in (result.get('message') or '').lower() else 400
    return jsonify(result), status
  return jsonify(result), 201


@app.route('/api/update-note/<note_id>', methods=['POST'])
def api_update_note(note_id):
  """
  Update note content. Body: { note }.
  """
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  existing = model_get_note_by_id(note_id)
  if not existing.get('success'):
    return jsonify({'success': False, 'message': 'Note not found'}), 404

  data = request.get_json(silent=True) or {}
  note = data.get('note')
  ok, note_or_err = model_validate_note_content(note)
  if not ok:
    return jsonify({'success': False, 'message': note_or_err}), 400

  result = model_update_note(note_id, user_id, {'note': note_or_err})
  if not result.get('success'):
    return jsonify(result), 400
  return jsonify(result), 200


@app.route('/api/delete-note/<note_id>', methods=['DELETE'])
def api_delete_note(note_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  existing = model_get_note_by_id(note_id)
  if not existing.get('success'):
    return jsonify({'success': False, 'message': 'Note not found'}), 404

  result = model_delete_note(note_id, user_id)
  if not result.get('success'):
    return jsonify(result), 400
  return jsonify(result), 200


@app.route('/api/note/<note_id>', methods=['GET'])
def api_get_note(note_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  result = model_get_note_by_id(note_id)
  if not result.get('success'):
    return jsonify({'success': False, 'message': 'Note not found'}), 404
  return jsonify(result), 200


@app.route('/api/notes-for-case/<case_id>', methods=['GET'])
def api_notes_for_case(case_id):
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  case = get_case_by_id(case_id, apply_infringement_filters=False)
  if case is None:
    return jsonify({'success': False, 'message': 'Case not found'}), 404

  result = model_get_notes_for_case(case_id)
  return jsonify(result), 200


@app.route('/api/notes-for-section/<case_id>', methods=['GET', 'POST'])
def api_notes_for_section(case_id):
  """
  List notes under a major UI section.

  Pass section as JSON body (POST) or query JSON:
    { "type": "claim" }
    { "type": "product", "entry_id": "..." }
    { "type": "description" }
  """
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  case = get_case_by_id(case_id, apply_infringement_filters=False)
  if case is None:
    return jsonify({'success': False, 'message': 'Case not found'}), 404

  section = None
  if request.method == 'POST':
    data = request.get_json(silent=True) or {}
    section = data.get('section', data)
  else:
    # GET: accept nested query keys or a JSON ``section`` string
    section_type = request.args.get('type')
    entry_id = request.args.get('entry_id')
    if section_type:
      section = {'type': section_type}
      if entry_id:
        section['entry_id'] = entry_id
    else:
      raw = request.args.get('section')
      if raw:
        try:
          import json as _json
          section = _json.loads(raw)
        except Exception:
          return jsonify({
            'success': False,
            'message': 'Invalid section query; use type= / entry_id= or JSON section=',
          }), 400

  if not section:
    return jsonify({
      'success': False,
      'message': 'section is required (type, and entry_id for product)',
    }), 400

  result = model_get_notes_for_major_section(case_id, section)
  if not result.get('success'):
    return jsonify(result), 400
  return jsonify(result), 200


# ---------------------------------------------------------------------------
# PDF reports
# ---------------------------------------------------------------------------

def _report_pdf_filename(title: str) -> str:
  """Turn a report header title into a safe download filename."""
  raw = (title or 'Patent_Gap_Report').strip()
  cleaned = []
  for ch in raw:
    if ch.isalnum() or ch in ('-', '_'):
      cleaned.append(ch)
    elif ch.isspace() or ch in ('/', '\\', ':', '|'):
      cleaned.append('_')
  name = ''.join(cleaned).strip('_') or 'Patent_Gap_Report'
  while '__' in name:
    name = name.replace('__', '_')
  return f'{name[:180]}.pdf'


def _pdf_download_response(pdf_bytes: bytes, filename: str):
  return Response(
    stream_with_context(chunk_generator(pdf_bytes)),
    mimetype='application/pdf',
    headers={
      'Content-Disposition': f'attachment; filename="{filename}"',
      'Content-Length': str(len(pdf_bytes)),
    },
  ), 200


def _normalize_report_kind(kind: str):
  """
  Accept product/patent (and plural forms). Returns 'product' | 'patent' or None.
  """
  value = (kind or '').strip().lower()
  if value in ('product', 'products'):
    return 'product'
  if value in ('patent', 'patents'):
    return 'patent'
  return None


def _user_can_access_case(user_id: str, case: dict) -> bool:
  if not case or not user_id:
    return False
  if user_id == case.get('created_by') or user_id == case.get('owner'):
    return True
  editors = case.get('assigned_editors') or []
  return user_id in editors


def _user_can_access_folder(user_id: str, folder: dict) -> bool:
  if not folder or not user_id:
    return False
  allowed = {
    folder.get('created_by'),
    folder.get('owner'),
    *(folder.get('editors') or []),
    *(folder.get('viewers') or []),
  }
  return user_id in allowed


@app.route('/api/report/single-infringement/<case_id>/<infringement_id>', methods=['GET'])
def api_report_single_infringement(case_id, infringement_id):
  """
  Download Patent vs Infringement PDF for one product/patent hit.

  Query:
    kind = product | patent  (required)
  """
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  kind = _normalize_report_kind(request.args.get('kind'))
  if not kind:
    return jsonify({
      'success': False,
      'message': 'Query param kind is required (product or patent)',
    }), 400

  case_id = (case_id or '').strip()
  infringement_id = (infringement_id or '').strip()
  if not case_id or not infringement_id:
    return jsonify({
      'success': False,
      'message': 'case_id and infringement_id are required',
    }), 400

  case = get_case_by_id(case_id)
  if case is None:
    return jsonify({'success': False, 'message': 'Case not found'}), 404
  if not _user_can_access_case(user_id, case):
    return jsonify({'success': False, 'message': 'Permission denied'}), 403

  from reports.data_processors import (
    classify_hit,
    extract_hit,
    extract_patent_id,
    find_infringement_entry,
    header_title_patent_vs,
  )
  from reports import build_patent_vs_infringement_report

  entry = find_infringement_entry(case, infringement_id)
  if entry is None:
    return jsonify({
      'success': False,
      'message': f'Infringement not found on case: {infringement_id}',
    }), 404

  entry_kind = classify_hit(entry)
  if entry_kind != kind:
    return jsonify({
      'success': False,
      'message': (
        f'Infringement kind mismatch: expected {kind}, '
        f'found {entry_kind} for id {infringement_id}'
      ),
    }), 400

  try:
    pdf_bytes = build_patent_vs_infringement_report(case_id, infringement_id, user_id=user_id)
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400
  except Exception as e:
    print(f'ERROR: single-infringement report failed: {e}')
    return jsonify({
      'success': False,
      'message': f'Failed to build report: {str(e)}',
    }), 500

  hit = extract_hit(entry)
  title = header_title_patent_vs(extract_patent_id(case), hit.entry_id)
  return _pdf_download_response(pdf_bytes, _report_pdf_filename(title))


@app.route('/api/report/all-infringements/<case_id>', methods=['GET'])
def api_report_all_infringements(case_id):
  """
  Download Products or Patents Infringements PDF for a case.

  Query:
    kind = product | patent  (required)
  """
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  kind = _normalize_report_kind(request.args.get('kind'))
  if not kind:
    return jsonify({
      'success': False,
      'message': 'Query param kind is required (product or patent)',
    }), 400

  case_id = (case_id or '').strip()
  if not case_id:
    return jsonify({'success': False, 'message': 'case_id is required'}), 400

  case = get_case_by_id(case_id)
  if case is None:
    return jsonify({'success': False, 'message': 'Case not found'}), 404
  if not _user_can_access_case(user_id, case):
    return jsonify({'success': False, 'message': 'Permission denied'}), 403

  from reports.data_processors import (
    extract_patent_id,
    filter_hits_by_kind,
    header_title_hit_kind,
  )
  from reports import build_products_patents_infringements_report

  hit_kind = 'products' if kind == 'product' else 'patents'
  entries = filter_hits_by_kind(case.get('infringements') or [], hit_kind)
  if not entries:
    return jsonify({
      'success': False,
      'message': f'No {kind} infringements found on this case',
    }), 404

  try:
    pdf_bytes = build_products_patents_infringements_report(
      case_id,
      hit_kind=hit_kind,
      user_id=user_id,
    )
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400
  except Exception as e:
    print(f'ERROR: all-infringements report failed: {e}')
    return jsonify({
      'success': False,
      'message': f'Failed to build report: {str(e)}',
    }), 500

  title = header_title_hit_kind(extract_patent_id(case), hit_kind)
  return _pdf_download_response(pdf_bytes, _report_pdf_filename(title))


@app.route('/api/report/patent-reports', methods=['POST'])
def api_report_patent_reports():
  """Download an admin-only PDF for cases across accounts."""
  expected = os.environ.get('ADMIN_REPORT_TOKEN', '').strip()
  scheme, _, supplied = request.headers.get('Authorization', '').partition(' ')
  if not expected or scheme.lower() != 'bearer' or not compare_report_token(
    supplied.encode('utf-8'), expected.encode('utf-8'),
  ):
    return jsonify({'success': False, 'message': 'Admin report authorization required'}), 401, {
      'WWW-Authenticate': 'Bearer',
    }

  payload = request.get_json(silent=True)
  if not isinstance(payload, dict):
    return jsonify({'success': False, 'message': 'Expected a JSON object'}), 400
  selectors = {}
  for field in ('case_ids', 'patent_ids'):
    values = payload.get(field, [])
    if not isinstance(values, list) or any(
      not isinstance(value, str) or not value.strip() for value in values
    ):
      return jsonify({'success': False, 'message': f'{field} must be an array of nonblank strings'}), 400
    selectors[field] = [value.strip() for value in values]
  if not any(selectors.values()):
    return jsonify({'success': False, 'message': 'Supply at least one case ID or patent ID'}), 400

  page_limit = payload.get('page_limit')
  page_number = payload.get('page_number', 1)
  if page_limit is not None and (
    isinstance(page_limit, bool) or not isinstance(page_limit, int) or page_limit < 1
  ):
    return jsonify({'success': False, 'message': 'page_limit must be a positive integer'}), 400
  if page_limit is not None and (
    isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1
  ):
    return jsonify({'success': False, 'message': 'page_number must be a positive integer'}), 400
  if page_limit is None and 'page_number' in payload:
    return jsonify({'success': False, 'message': 'page_number requires page_limit'}), 400

  from reports import PatentReportsNotFound, build_patent_reports
  from reports.admin_report_sessions import (
    AdminReportSessionError,
    create_admin_report_session,
  )
  from reports.builders import (
    patent_report_groups,
    rank_patent_report_groups,
    render_patent_report_groups,
  )
  from reports.data_processors import resolve_patent_report_cases

  try:
    if page_limit is None:
      pdf, title = build_patent_reports(**selectors)
      session_id = None
    else:
      candidates = resolve_patent_report_cases(selectors['case_ids'], selectors['patent_ids'])
      if not candidates:
        raise PatentReportsNotFound('No cases matched the supplied IDs')
      session = create_admin_report_session(
        rank_patent_report_groups(patent_report_groups(candidates)),
        page_limit,
      )
      session_id = session['session_id']
      pdf, title = _paged_admin_report_pdf(
        session, page_number=page_number, base_url=request.url_root,
      )
  except PatentReportsNotFound as exc:
    return jsonify({'success': False, 'message': str(exc)}), 404
  except AdminReportSessionError as exc:
    return jsonify({'success': False, 'message': str(exc)}), 404
  except ValueError as exc:
    return jsonify({'success': False, 'message': str(exc)}), 400
  except Exception:
    app.logger.exception('Admin patent report generation failed')
    return jsonify({'success': False, 'message': 'Failed to build patent report'}), 500
  response, status = _pdf_download_response(pdf, _report_pdf_filename(title))
  response.headers['Cache-Control'] = 'no-store'
  if session_id:
    response.headers['X-Report-Session-Id'] = session_id
  return response, status


def _optional_positive_int(raw, name):
  if raw is None or raw == '':
    return None
  try:
    value = int(raw)
  except (TypeError, ValueError) as exc:
    raise ValueError(f'{name} must be a positive integer') from exc
  if value < 1:
    raise ValueError(f'{name} must be a positive integer')
  return value


def _paged_admin_report_pdf(session, *, page_number=None, start_point=None, count=None, base_url=''):
  from reports.admin_report_sessions import slice_admin_report_session
  from reports.builders import render_patent_report_groups

  page = slice_admin_report_session(
    session, page_number=page_number, start_point=start_point, count=count,
  )
  title = (
    f"Patents {page['start_point']}-{page['end_point']} of {page['total']}"
  )
  subtitle = (
    'Patent and product findings ranked by the strongest product similarity.'
  )
  next_url = None
  next_label = None
  if page['next_start'] is not None:
    next_label = (
      f"Get Next {page['next_count']}/{page['total']} Patent Reports"
    )
    next_url = (
      f"{base_url.rstrip('/')}/api/report/patent-reports/session/{session['session_id']}"
      f"?start_point={page['next_start']}&count={page['next_count']}"
      f"&page_number={page['next_page']}"
    )
  include_overview = page['start_point'] == 1
  overview_note = None
  slice_note = None
  if include_overview:
    if page['end_point'] < page['total']:
      overview_note = (
        f"This report shows the first {page['count']} patents from the overview above. "
        f"Those patents are ordered by relevance. "
        f"Use the link on the last page to generate and download the next "
        f"{page['next_count']} of the {page['total']} patents."
      )
    else:
      overview_note = (
        f"This report shows all {page['total']} patents from the overview above. "
        "Those patents are ordered by relevance."
      )
  else:
    slice_note = (
      f"This report shows patents {page['start_point']}-{page['end_point']} of {page['total']}. "
      "Those patents are ordered by relevance."
    )
    if page['next_count'] is not None:
      slice_note += (
        f" Use the link on the last page to generate and download the next "
        f"{page['next_count']} of the {page['total']} patents."
      )
  return render_patent_report_groups(
    page['groups'],
    title=title,
    subtitle=subtitle,
    next_report_url=next_url,
    next_report_label=next_label,
    overview_groups=session.get('patent_groups') if include_overview else None,
    overview_note=overview_note,
    include_overview=include_overview,
    slice_note=slice_note,
  )


@app.route('/api/report/patent-reports/session/<session_id>', methods=['GET'])
def api_report_patent_reports_session(session_id):
  """Download the next saved admin patent-report page. No bearer token."""
  from reports.admin_report_sessions import AdminReportSessionError, load_admin_report_session

  try:
    session = load_admin_report_session(session_id)
    pdf, title = _paged_admin_report_pdf(
      session,
      page_number=_optional_positive_int(request.args.get('page_number'), 'page_number'),
      start_point=_optional_positive_int(request.args.get('start_point'), 'start_point'),
      count=_optional_positive_int(request.args.get('count'), 'count'),
      base_url=request.url_root,
    )
  except AdminReportSessionError as exc:
    return jsonify({'success': False, 'message': str(exc)}), 404
  except ValueError as exc:
    return jsonify({'success': False, 'message': str(exc)}), 400
  except Exception:
    app.logger.exception('Admin patent report session download failed')
    return jsonify({'success': False, 'message': 'Failed to build patent report'}), 500
  response, status = _pdf_download_response(pdf, _report_pdf_filename(title))
  response.headers['Cache-Control'] = 'no-store'
  return response, status


@app.route('/api/report/latest-updates/<folder_id>', methods=['GET'])
def api_report_latest_updates(folder_id):
  """
  Download What's New portfolio PDF.

  Path:
    folder_id — real folder id, or ``unsorted``
  """
  user_id = get_user_id()
  if not user_id:
    return jsonify({'success': False, 'message': 'Not authenticated'}), 401

  folder_key = (folder_id or '').strip()
  if not folder_key:
    return jsonify({'success': False, 'message': 'folder_id is required'}), 400

  portfolio_name = folder_key
  if folder_key.lower() == 'unsorted':
    portfolio_name = 'unsorted'
  else:
    folder = model_get_folder(folder_key)
    if not folder:
      return jsonify({'success': False, 'message': 'Folder not found'}), 404
    if not _user_can_access_folder(user_id, folder):
      return jsonify({'success': False, 'message': 'Permission denied'}), 403
    portfolio_name = (folder.get('name') or folder_key).strip() or folder_key

  from reports import build_whats_new_report

  try:
    pdf_bytes = build_whats_new_report(user_id, folder_id=folder_key)
  except ValueError as e:
    return jsonify({'success': False, 'message': str(e)}), 400
  except Exception as e:
    print(f'ERROR: latest-updates report failed: {e}')
    return jsonify({
      'success': False,
      'message': f'Failed to build report: {str(e)}',
    }), 500

  filename = _report_pdf_filename(f'What_is_new_in_{portfolio_name}_patents')
  return _pdf_download_response(pdf_bytes, filename)


if __name__ == '__main__':
    port = app.config['PORT']
    debug = app.config['DEBUG']
    print(f"Starting Flask app on port {port}")
    app.run(host='0.0.0.0', port=port, debug=debug)